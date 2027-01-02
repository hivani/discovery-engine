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
# Gemini's OpenAI-compatible chat completions endpoint (current Google docs).
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_CACHE_DIR = Path("data/cache/llm")
DEFAULT_TIMEOUT = 30
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


class QuotaExhausted(RuntimeError):
    """Raised when a provider reports a daily quota exhaustion (no long waits)."""


class ModelPermissionBlocked(RuntimeError):
    """Raised when a model is blocked for the organisation; try the next model."""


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


def _post_json(url: str, payload: dict, api_key: str, timeout: int = DEFAULT_TIMEOUT) -> dict:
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


def model_chain() -> list[tuple[str, str, str]]:
    """Return ordered (provider, model_id, api_key) triples: Groq models, then Gemini.

    No keys are logged or returned by callers of this function in outputs; keys are
    only passed to the HTTP layer.
    """
    load_dotenv()
    chain: list[tuple[str, str, str]] = []
    groq_key = os.environ.get("GROQ_API_KEY", "")
    models_raw = os.environ.get("GROQ_MODELS", "").strip()
    if not models_raw:
        single = os.environ.get("GROQ_MODEL", "").strip()
        if single:
            models_raw = single
    for model in [m.strip() for m in models_raw.split(",") if m.strip()]:
        if groq_key:
            chain.append(("groq", model, groq_key))

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    gemini_model = os.environ.get("GEMINI_MODEL", "").strip()
    if gemini_key and gemini_model:
        chain.append(("gemini", gemini_model, gemini_key))
    return chain


def _endpoint_for(provider: str) -> str:
    return GEMINI_ENDPOINT if provider == "gemini" else GROQ_ENDPOINT


def _is_per_day_429(retry_after: str | None, body: str) -> bool:
    low = (body or "").lower()
    if "per day" in low or "rpd" in low or "tpd" in low:
        return True
    try:
        if retry_after is not None and float(retry_after) > 120:
            return True
    except ValueError:
        pass
    return False


def _is_permission_blocked(body: str) -> bool:
    return "model_permission_blocked_org" in (body or "").lower()


def _post_json_with_backoff(
    payload: dict,
    *,
    provider: str,
    api_key: str,
    timeout: int = DEFAULT_TIMEOUT,
    min_interval_s: float = 1.0,
    post_json=None,
    sleep_fn=None,
    clock=None,
) -> dict:
    """POST with 30s timeout, immediate QuotaExhausted on per-day 429, <=3 retries otherwise.

    Raises QuotaExhausted, ModelPermissionBlocked, or RuntimeError.
    """
    post = post_json or _post_json
    slp = sleep_fn or time.sleep
    now = clock or time.time
    global _last_call_ts
    url = _endpoint_for(provider)
    max_retries = 3
    backoff = 2.0
    for retry in range(max_retries + 1):
        wait = min_interval_s - (now() - _last_call_ts)
        if wait > 0:
            slp(wait)
        try:
            resp = post(url, payload, api_key=api_key, timeout=timeout)
            _last_call_ts = now()
            return resp
        except urllib.error.HTTPError as e:
            _last_call_ts = now()
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:1000]
            except Exception:
                pass
            retry_after = e.headers.get("Retry-After") if e.headers else None
            if e.code == 403 and _is_permission_blocked(body):
                raise ModelPermissionBlocked(f"HTTP 403 model_permission_blocked_org: {body}") from e
            if e.code == 429:
                if _is_per_day_429(retry_after, body):
                    raise QuotaExhausted(
                        "Daily quota exhausted (429 per day / RPD / TPD or Retry-After > 120s). "
                        "Stopping now; resume later with the cache."
                    ) from e
                if retry < max_retries:
                    try:
                        sleep_s = max(float(retry_after or 0), backoff)
                    except ValueError:
                        sleep_s = backoff
                    slp(min(sleep_s, 30.0))
                    backoff = min(backoff * 2, 30.0)
                    continue
            if e.code in (429, 503) and retry < max_retries:
                slp(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            _last_call_ts = now()
            if retry < max_retries:
                slp(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            raise
    raise RuntimeError("Exhausted HTTP retries")


_last_call_ts = 0.0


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
    provider: str | None = None,
    max_retries: int = 2,
    min_interval_s: float = 1.0,
    timeout: int = DEFAULT_TIMEOUT,
    post_json=None,
    sleep_fn=None,
    clock=None,
    chain: list[tuple[str, str, str]] | None = None,
) -> dict:
    """Call the model chain and return schema-validated JSON.

    Return dict: ok, data, error, cached, attempts, raw, model_used, provider.
    A per-day 429 (QuotaExhausted) stops the chain immediately.
    """
    load_dotenv()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = _cache_path(cache_dir, item_id, prompt_key)
    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if cached.get("ok") and cached.get("data") is not None:
            cached["cached"] = True
            return cached

    if chain is None:
        if model and api_key:
            chain = [(provider or "groq", model, api_key)]
        elif model:
            chain = [(provider or "groq", model, api_key or os.environ.get("GROQ_API_KEY", ""))]
        else:
            chain = model_chain()
    if not chain:
        raise RuntimeError("No model configured (set GROQ_MODELS/GROQ_MODEL, optionally GEMINI_API_KEY and GEMINI_MODEL)")

    last_error = None
    last_raw = ""
    attempts = 0
    errors_seen: list[str] = []
    for prov, model_id, key in chain:
        if not key:
            continue
        payload = {
            "model": model_id,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        for attempt in range(max_retries + 1):
            attempts += 1
            try:
                resp = _post_json_with_backoff(
                    payload,
                    provider=prov,
                    api_key=key,
                    timeout=timeout,
                    min_interval_s=min_interval_s,
                    post_json=post_json,
                    sleep_fn=sleep_fn,
                    clock=clock,
                )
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
                        "model_used": model_id,
                        "provider": prov,
                    }
                    cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                    return result
                last_error = "Schema validation failed: " + "; ".join(errors[:8])
                errors_seen.append(last_error)
            except QuotaExhausted as e:
                # Stop immediately: no long waits, no further models.
                return {
                    "ok": False,
                    "data": None,
                    "error": str(e),
                    "cached": False,
                    "attempts": attempts,
                    "raw": last_raw,
                    "model_used": model_id,
                    "provider": prov,
                    "quota_exhausted": True,
                }
            except ModelPermissionBlocked as e:
                errors_seen.append(str(e))
                last_error = str(e)
                break  # skip this model, try the next one
            except Exception as e:  # noqa: BLE001 - controlled failure
                last_error = f"{type(e).__name__}: {e}"
                errors_seen.append(last_error)

    return {
        "ok": False,
        "data": None,
        "error": last_error or "Unknown error",
        "cached": False,
        "attempts": attempts,
        "raw": last_raw,
        "model_used": None,
        "provider": None,
        "errors": errors_seen,
    }
