import unittest
from unittest.mock import patch

from pipeline.open_code import run_open_coding


class OpenCodeTests(unittest.TestCase):
    def test_quote_check_and_schema_handling(self):
        rows = [
            {"id": "r1", "source": "Reddit", "text": "We split the bill but I had to remind them twice."},
            {"id": "r2", "source": "Reddit", "text": "Nothing useful here."},
        ]

        def fake_call_llm_json(**kwargs):
            user = kwargs["user_prompt"]
            if "remind them twice" in user:
                return {"ok": True, "cached": False, "attempts": 1, "error": None, "data": {"topics": [
                    {"topic_label": "awkward reminding", "quote": "remind them twice"},
                    {"topic_label": "invented", "quote": "this quote is not there"},
                ]}}
            return {"ok": True, "cached": False, "attempts": 1, "error": None, "data": {"topics": []}}

        with patch("pipeline.open_code.call_llm_json", side_effect=fake_call_llm_json):
            out_rows, summary = run_open_coding(rows, limit=0, seed=42, cache_dir="/tmp/nocache", min_interval_s=0)

        self.assertEqual(summary["rows_processed"], 2)
        self.assertEqual(summary["rows_ok"], 2)
        self.assertEqual(summary["topics_produced"], 2)
        self.assertEqual(summary["topics_kept"], 1)
        self.assertEqual(summary["topics_dropped_quote_check"], 1)
        self.assertEqual(out_rows, [{
            "row_id": "r1",
            "source": "Reddit",
            "topic_label": "awkward reminding",
            "quote": "remind them twice",
            "mapped_theme_id": "",
        }])


if __name__ == "__main__":
    unittest.main()
