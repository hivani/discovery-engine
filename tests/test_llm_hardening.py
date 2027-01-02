import json
import socket
import urllib.error
import unittest
import warnings
from pathlib import Path
from unittest import mock

from pipeline import llm, tag

warnings.filterwarnings("ignore", category=ResourceWarning)

MINIMAL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}


def http_error(code: int, body: str = "", headers: dict | None = None) -> urllib.error.HTTPError:
    err = urllib.error.HTTPError(
        "https://example.invalid/chat/completions",
        code,
        "err",
        headers or {},
        __import__("io").BytesIO(body.encode("utf-8")),
    )
    err.addinfourl = None  # avoid ResourceWarning on unread body
    return err


def ok_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


class LlmHardeningTests(unittest.TestCase):
    def setUp(self):
        llm._last_call_ts = 0.0
        import tempfile

        self._tmp = tempfile.TemporaryDirectory(prefix="discovery-engine-llm-")
        self.addCleanup(self._tmp.cleanup)
        self._cache = Path(self._tmp.name) / "cache"

    def _call(self, *, chain, post_json, sleeps=None):
        sleeps = sleeps if sleeps is not None else []
        return llm.call_llm_json(
            system_prompt="system",
            user_prompt="user",
            schema=MINIMAL_SCHEMA,
            item_id="item-1",
            prompt_key="test_prompt",
            cache_dir=self._cache,
            chain=chain,
            post_json=post_json,
            sleep_fn=lambda s: sleeps.append(s),
            clock=lambda: 1000.0,
            min_interval_s=0.0,
            timeout=30,
        )

    def test_timeout_is_30_seconds_and_fails_cleanly(self):
        seen = []

        def fake_post(url, payload, *, api_key, timeout):
            seen.append(timeout)
            raise urllib.error.URLError(socket.timeout("timed out"))

        chain = [("groq", "model-a", "fake-key")]
        res = self._call(chain=chain, post_json=fake_post)
        self.assertFalse(res["ok"])
        self.assertTrue(seen)
        self.assertTrue(all(t == 30 for t in seen))

    def test_429_per_day_raises_quota_exhausted_immediately(self):
        sleeps = []

        def fake_post(url, payload, *, api_key, timeout):
            raise http_error(429, '{"error": {"message": "Rate limit reached, 10000 tokens per day (RPD)"}}', {"Retry-After": "86400"})

        res = self._call(chain=[("groq", "model-a", "k"), ("gemini", "model-b", "k2")], post_json=fake_post, sleeps=sleeps)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("quota_exhausted"))
        self.assertEqual(res["error"].split("(")[0].strip(), "Daily quota exhausted")
        self.assertEqual(res["attempts"], 1)
        self.assertEqual(sleeps, [])

    def test_429_retry_after_over_120_seconds_is_quota_exhausted(self):
        sleeps = []

        def fake_post(url, payload, *, api_key, timeout):
            raise http_error(429, '{"error": {"message": "too many requests"}}', {"Retry-After": "121"})

        res = self._call(chain=[("groq", "model-a", "k")], post_json=fake_post, sleeps=sleeps)
        self.assertTrue(res.get("quota_exhausted"))
        self.assertEqual(sleeps, [])

    def test_429_per_minute_then_success(self):
        calls = {"n": 0}
        sleeps = []

        def fake_post(url, payload, *, api_key, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                raise http_error(429, '{"error": {"message": "Rate limit reached per minute"}}', {"Retry-After": "1"})
            return ok_response('{"answer": "ok"}')

        res = self._call(chain=[("groq", "model-a", "k")], post_json=fake_post, sleeps=sleeps)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"], {"answer": "ok"})
        self.assertEqual(calls["n"], 2)
        self.assertTrue(all(s <= 30 for s in sleeps))

    def test_403_model_permission_blocked_falls_back_to_next_model(self):
        calls = []

        def fake_post(url, payload, *, api_key, timeout):
            calls.append(payload["model"])
            if payload["model"] == "model-a":
                raise http_error(403, '{"error": {"message": "model_permission_blocked_org"}}')
            return ok_response('{"answer": "from-b"}')

        res = self._call(
            chain=[("groq", "model-a", "k1"), ("groq", "model-b", "k1"), ("gemini", "gemini-x", "k2")],
            post_json=fake_post,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"], {"answer": "from-b"})
        self.assertEqual(res["model_used"], "model-b")
        self.assertEqual(calls, ["model-a", "model-b"])
        self.assertEqual(res["attempts"], 2)

    def test_invalid_json_then_valid_json_and_think_text_stripped(self):
        calls = {"n": 0}

        def fake_post(url, payload, *, api_key, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                return ok_response("<think>reasoning</think>not json at all")
            return ok_response('<think>hidden</think>Here is JSON: {"answer": "yes"}')

        res = self._call(chain=[("groq", "model-a", "k")], post_json=fake_post)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"], {"answer": "yes"})
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["model_used"], "model-a")

    def test_model_chain_groq_then_gemini(self):
        with mock.patch.dict(
            "os.environ",
            {
                "GROQ_API_KEY": "gkey",
                "GROQ_MODELS": "m1, m2",
                "GEMINI_API_KEY": "gemkey",
                "GEMINI_MODEL": "gem-1",
            },
            clear=False,
        ):
            chain = llm.model_chain()
        self.assertEqual([(p, m) for p, m, _ in chain], [("groq", "m1"), ("groq", "m2"), ("gemini", "gem-1")])
        self.assertEqual([k for _, _, k in chain], ["gkey", "gkey", "gemkey"])

    def test_tag_cache_only_makes_zero_api_calls(self):
        cache = Path("/tmp/discovery-engine-llm-tests/tag_cache")
        cache.mkdir(parents=True, exist_ok=True)
        row = {"id": "cache-item-1", "source": "Google Play", "url": "", "date": "", "text": "We split the bill."}
        codebook = {"themes": [{"id": "settled_quickly", "name": "Settled quickly", "description": "d"}]}
        schema = tag.load_schema()
        user_prompt = tag.build_user_prompt(row, codebook, schema)
        tag_data = {
            "relevant": True,
            "group_type": "trip_friends",
            "group_size": "not_stated",
            "amount_hint": "not_stated",
            "speaker_role": "not_stated",
            "stage": "not_stated",
            "settle_method": "not_stated",
            "speed_signal": "not_stated",
            "app_mentioned": ["none"],
            "trust_issue": "none",
            "messaged_group_outside_app": "not_stated",
            "tone": "neutral",
            "themes": [{"theme_id": "settled_quickly", "quote": "split the bill", "confidence": 1}],
            "expectation_text": None,
            "unmet_need": None,
            "rationale": "r",
        }
        cache_file = llm._cache_path(cache, row["id"], "tag_v2")
        cache_file.write_text(json.dumps({"ok": True, "data": tag_data, "error": None, "attempts": 1, "raw": ""}), encoding="utf-8")

        with mock.patch("pipeline.tag._call_tag_llm", side_effect=AssertionError("API called")):
            raw, verified, summary = tag.tag_rows([row], codebook=codebook, schema=schema, cache_dir=cache, cache_only=True)
        self.assertEqual(summary["items_ok"], 1)
        self.assertEqual(summary["items_cached"], 1)
        self.assertEqual(summary["items_failed"], 0)
        self.assertEqual(verified[0]["verified_tag"]["themes"][0]["theme_id"], "settled_quickly")


if __name__ == "__main__":
    unittest.main()
