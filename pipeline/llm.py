import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_CACHE_DIR = Path("data/cache/llm")
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def load_dotenv(path: str | Path = ".env") -> None:
    """Load KEY=VALUE lines from a .env file into os.environ if not already set."""
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _cache_path(cache_dir: Path, item_id: str, prompt_key: str) -> Path:
    digest = hashlib.sha256(f"{prompt_key}\n{item_id}".encode("utf-8")).hexdigest()[:24]
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", item_id)[:80]
    return cache_dir / f"{safe_id}__{digest}.json"


def _strip_think(text: str) -> str:
    text = THINK_RE.sub("", text).strip()
    # Some models emit an unclosed <think> preamble; drop it defensively.
    if "<think" in text.lower():
        text = re.sub(r"(?is)<think.*", "", text).strip()
    return text


def _extract_json(text: str) -> Any:
    text = _strip_think(text)
    # Direct parse first.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Fallback: grab the outermost JSON object/array.
    m = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
    if m:
        return json.loads(m.group(1))
    raise json.JSONDecodeError("No JSON object found", text, 0)


def _validate(value: Any, schema: dict, path: str = "$") -> list[str]:
    errors: list[str] = []
    if "anyOf" in schema:
        if not any(not _validate(value, s, path) for s in schema["anyOf"]):
            errors.append(f"{path}: value does not match anyOf")
        return errors

    t = schema.get("type")
    if t == "object":
        if not isinstance(value, dict):
            return [f"{path}: expected object"]
        req = schema.get("required", [])
        for k in req:
            if k not in value:
                errors.append(f"{path}.{k}: missing required field")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    errors.append(f"{path}.{k}: unexpected property")
        for k, v in value.items():
            if k in props:
                errors.extend(_validate(v, props[k], f"{path}.{k}"))
        return errors

    if t == "array":
        if not isinstance(value, list):
            return [f"{path}: expected array"]
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: expected at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: expected at most {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            # JSON-serialise for stable comparison.
            seen = set()
            for item in value:
                key = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if key in seen:
                    errors.append(f"{path}: items must be unique")
                    break
                seen.add(key)
        item_schema = schema.get("items")
        if item_schema:
            for i, item in enumerate(value):
                errors.extend(_validate(item, item_schema, f"{path}[{i}]"))
        return errors

    if t == "string":
        if not isinstance(value, str):
            return [f"{path}: expected string"]
        if "enum" in schema and value not in schema["enum"]:
            errors.append(f"{path}: {value!r} not in enum")
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string shorter than minLength")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string longer than maxLength")
        return errors

    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return [f"{path}: expected integer"]
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum")
        return errors

    if t == "boolean":
        if not isinstance(value, bool):
            return [f"{path}: expected boolean"]
        return errors

    if t == "null":
        if value is not None:
            return [f"{path}: expected null"]
        return errors

    # If no type declared, accept (keeps validator permissive for unknown fragments).
    return errors


def validate_json(value: Any, schema: dict) -> tuple[bool, list[str]]:
    errors = _validate(value, schema)
    return (len(errors) == 0, errors)


_SSL_CADATA: str | None = None


def _ssl_context() -> ssl.SSLContext:
    """Use a working CA bundle; python.org builds on macOS ship without cert.pem."""
    global _SSL_CADATA
    ctx = ssl.create_default_context()
    if ssl.get_default_verify_paths().openssl_cafile and Path(
        ssl.get_default_verify_paths().openssl_cafile
    ).exists():
        return ctx
    env_ca = os.environ.get("SSL_CERT_FILE")
    if env_ca and Path(env_ca).exists():
        return ssl.create_default_context(cafile=env_ca)
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    if sys.platform == "darwin" and _SSL_CADATA is None:
        try:
            out = subprocess.run(
                [
                    "security",
                    "find-certificate",
                    "-a",
                    "-p",
                    "/System/Library/Keychains/SystemRootCertificates.keychain",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            if "BEGIN CERTIFICATE" in out:
                _SSL_CADATA = out
        except Exception:
            pass
    if _SSL_CADATA:
        return ssl.create_default_context(cadata=_SSL_CADATA)
    return ctx


def _post_json(url: str, payload: dict, api_key: str, timeout: int = 60) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "discovery-engine/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_llm_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict,
    item_id: str,
    prompt_key: str,
    cache_dir: str | Path = DEFAULT_CACHE_DIR,
    model: str | None = None,
    api_key: str | None = None,
    max_retries: int = 2,
    min_interval_s: float = 1.0,
    timeout: int = 60,
) -> dict:
    """
    Call Groq chat completions and return validated JSON.

    Returns a dict with keys:
      - ok: bool
      - data: validated JSON object on success, else None
      - error: message on failure
      - cached: bool
      - attempts: int
      - raw: last raw model text (for debugging)
    """
    load_dotenv()
    model = model or os.environ.get("GROQ_MODEL")
    api_key = api_key or os.environ.get("GROQ_API_KEY")
    if not model:
        raise RuntimeError("GROQ_MODEL is not set")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set")

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = _cache_path(cache_dir, item_id, prompt_key)
    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        # Trust cache only if it was a successful validated result.
        if cached.get("ok") and cached.get("data") is not None:
            cached["cached"] = True
            return cached

    last_error = None
    last_raw = ""
    attempts = 0
    # Total tries = 1 initial + max_retries retries on invalid JSON/parse/validation.
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        payload = {
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            # Ask for JSON output. json_object is broadly supported on Groq.
            "response_format": {"type": "json_object"},
        }
        try:
            resp = _post_json_with_backoff(payload, api_key=api_key, timeout=timeout, min_interval_s=min_interval_s)
            content = (
                resp.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
            )
            last_raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            parsed = _extract_json(last_raw)
            ok, errors = validate_json(parsed, schema)
            if ok:
                result = {
                    "ok": True,
                    "data": parsed,
                    "error": None,
                    "cached": False,
                    "attempts": attempts,
                    "raw": last_raw,
                }
                cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                return result
            last_error = "Schema validation failed: " + "; ".join(errors[:8])
        except Exception as e:  # noqa: BLE001 - surface as a controlled failure
            last_error = f"{type(e).__name__}: {e}"

    result = {
        "ok": False,
        "data": None,
        "error": last_error or "Unknown error",
        "cached": False,
        "attempts": attempts,
        "raw": last_raw,
    }
    # Cache failures too? No - failures should be retryable on next run (e.g. after prompt/schema fix).
    return result


_last_call_ts = 0.0


def _post_json_with_backoff(payload: dict, *, api_key: str, timeout: int, min_interval_s: float) -> dict:
    """POST with exponential backoff on 429/503 and basic rate spacing."""
    global _last_call_ts
    max_attempts = 5
    backoff = 2.0
    for attempt in range(max_attempts):
        # Respect a minimum interval between calls (free-tier friendliness).
        now = time.time()
        wait = min_interval_s - (now - _last_call_ts)
        if wait > 0:
            time.sleep(wait)
        try:
            resp = _post_json(GROQ_ENDPOINT, payload, api_key=api_key, timeout=timeout)
            _last_call_ts = time.time()
            return resp
        except urllib.error.HTTPError as e:
            _last_call_ts = time.time()
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            if e.code in (429, 503) and attempt < max_attempts - 1:
                retry_after = e.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    sleep_s = max(float(retry_after), backoff)
                else:
                    sleep_s = backoff
                time.sleep(sleep_s)
                backoff = min(backoff * 2, 30.0)
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            _last_call_ts = time.time()
            if attempt < max_attempts - 1:
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            raise
    raise RuntimeError("Exhausted HTTP retries")
