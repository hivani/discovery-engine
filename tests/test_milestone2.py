import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pipeline import clean, relevance, sample

M2_CSV = Path("data/raw/sample_milestone2.csv")
KEYWORDS = relevance.load_keywords("config/relevance_keywords.txt")


class Milestone2Tests(unittest.TestCase):
    def test_clean_csv_masks_counts_and_report(self):
        rows = clean.read_rows(M2_CSV)
        cleaned, report = clean.clean_rows(rows, date_from="2026-01-01", date_to="2026-12-31")

        self.assertEqual(report["rows_in"], 7)
        self.assertEqual(report["rows_out"], 6)
        self.assertEqual(report["dropped_out_of_range"], 0)
        self.assertEqual(report["dropped_duplicate"], 1)
        self.assertEqual(report["masks"], {"email": 1, "phone": 3, "upi": 1})

        by_id = {r["id"]: r["text"] for r in cleaned}
        self.assertEqual(
            by_id["c1"],
            "Call me on [PHONE] or [PHONE] about splitting the Goa trip Airbnb bill.",
        )
        self.assertEqual(
            by_id["c3"],
            "Email me at [EMAIL] or pay [UPI] for the group dinner bill.",
        )
        self.assertIn("[PHONE]", by_id["c4"])
        self.assertNotIn("c2", by_id)
        # c6 is Reddit (2025-01-01): date window applies only to app store reviews.
        self.assertIn("c6", by_id)

        # No raw personal data remains in any cleaned text.
        all_text = " ".join(r["text"] for r in cleaned)
        for pii in ["9876543210", "98765-43210", "90000 12345", "rahul.sharma@example.com", "rahul@oksbi"]:
            self.assertNotIn(pii, all_text)

    def test_dedupe_on_normalised_text_and_no_range(self):
        rows = [
            {"id": "a", "source": "s", "url": "", "date": "", "text": "We   Split the bill"},
            {"id": "b", "source": "s", "url": "", "date": "", "text": "we split the bill."[:-1]},
            {"id": "c", "source": "s", "url": "", "date": "", "text": "Different post"},
        ]
        cleaned, report = clean.clean_rows(rows)
        self.assertEqual(report["rows_in"], 3)
        self.assertEqual(report["rows_out"], 2)
        self.assertEqual(report["dropped_duplicate"], 1)
        self.assertEqual(report["dropped_out_of_range"], 0)
        self.assertEqual([r["id"] for r in cleaned], ["a", "c"])

    def test_relevance_masks_before_api_and_prefilter(self):
        self.assertTrue(relevance.keyword_prefilter("Let's split the bill", KEYWORDS)[0])
        self.assertFalse(relevance.keyword_prefilter("How to bake a cake", KEYWORDS)[0])

        prompt = relevance.build_user_prompt(
            "Call 9876543210 or email rahul.sharma@example.com / pay rahul@oksbi for the bill"
        )
        self.assertIn("[PHONE]", prompt)
        self.assertIn("[EMAIL]", prompt)
        self.assertIn("[UPI]", prompt)
        for pii in ["9876543210", "rahul.sharma@example.com", "rahul@oksbi"]:
            self.assertNotIn(pii, prompt)

    def test_relevance_classify_limit_progress_and_mock_llm(self):
        raw_rows = clean.read_rows(M2_CSV)
        rows, _ = clean.clean_rows(raw_rows, date_from="2026-01-01", date_to="2026-12-31")
        seen_prompts = []

        def fake_call_llm_json(**kwargs):
            seen_prompts.append(kwargs["user_prompt"])
            return {
                "ok": True,
                "data": {"relevant": True, "reason": "Group expense discussed."},
                "error": None,
                "cached": False,
                "attempts": 1,
                "raw": "",
            }

        buf = io.StringIO()
        with mock.patch("pipeline.relevance.call_llm_json", side_effect=fake_call_llm_json):
            with redirect_stdout(buf):
                results, summary = relevance.classify_rows(
                    rows, keywords=KEYWORDS, cache_dir="data/cache/test_m2_rel",
                    min_interval_s=0, limit=5, progress_every=2,
                )

        self.assertEqual(summary["items_total"], 5)
        self.assertEqual(summary["prefilter_passed"], 5)
        self.assertEqual(summary["prefilter_rejected"], 0)
        self.assertEqual(summary["llm_ok"], 5)
        self.assertEqual(summary["relevant_yes"], 5)
        self.assertEqual(summary["relevant_no"], 0)
        self.assertEqual(len(seen_prompts), 5)
        all_prompts = " ".join(seen_prompts)
        for marker in ["[PHONE]", "[EMAIL]", "[UPI]"]:
            self.assertIn(marker, all_prompts)
        for pii in ["9876543210", "rahul.sharma@example.com", "rahul@oksbi", "90000 12345"]:
            self.assertNotIn(pii, all_prompts)
        self.assertIn("5/5 processed", buf.getvalue())

    def test_sampling_no_overlap_and_repeatable_with_same_seed(self):
        rows = [
            {"id": f"{src}_{i}", "source": src, "url": "", "date": "", "text": f"post {src} {i}"}
            for src in ["reddit", "youtube", "app_review", "blog"]
            for i in range(10)
        ]
        d1, c1, r1 = sample.split_discovery_counting(rows, discovery_total=20, seed=42)
        d2, c2, r2 = sample.split_discovery_counting(rows, discovery_total=20, seed=42)

        self.assertEqual(r1["discovery_out"], 20)
        self.assertEqual(r1["counting_out"], 20)
        self.assertEqual(r1["overlap_ids"], [])
        self.assertEqual({r["id"] for r in d1} & {r["id"] for r in c1}, set())
        self.assertEqual({r["id"] for r in d1}, {r["id"] for r in d2})
        self.assertEqual({r["id"] for r in c1}, {r["id"] for r in c2})
        self.assertEqual(r1, r2)

        # Proportional: 5 from each of 4 sources.
        for src in ["reddit", "youtube", "app_review", "blog"]:
            self.assertEqual(r1["per_source"][src]["discovery"], 5)
            self.assertEqual(r1["per_source"][src]["counting"], 5)

    def test_sampling_default_300_proportional(self):
        rows = [
            {"id": f"r_{i}", "source": "reddit", "url": "", "date": "", "text": f"r{i}"}
            for i in range(600)
        ] + [
            {"id": f"y_{i}", "source": "youtube", "url": "", "date": "", "text": f"y{i}"}
            for i in range(200)
        ]
        d, c, r = sample.split_discovery_counting(rows, discovery_total=300, seed=7)
        self.assertEqual(r["discovery_out"], 300)
        self.assertEqual(r["per_source"]["reddit"]["discovery"], 225)
        self.assertEqual(r["per_source"]["youtube"]["discovery"], 75)
        self.assertEqual(len(d) + len(c), len(rows))
        self.assertEqual({x["id"] for x in d} & {x["id"] for x in c}, set())


if __name__ == "__main__":
    unittest.main()
