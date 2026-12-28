import json
import unittest
from pathlib import Path
from unittest import mock

from pipeline import tag
from pipeline.llm import validate_json
from pipeline.verify_quotes import quote_in_text, verify_item, verify_items

SAMPLE_CSV = Path("data/raw/sample_milestone1.csv")
SCHEMA = tag.load_schema()
CODEBOOK = tag.load_codebook()


def valid_tag(quote: str, theme_id: str = "forgot_to_settle") -> dict:
    return {
        "relevant": True,
        "group_type": "trip_friends",
        "group_size": "not_stated",
        "amount_hint": "not_stated",
        "speaker_role": "creator_payer",
        "stage": "waiting",
        "settle_method": "not_settled",
        "speed_signal": "longer",
        "app_mentioned": ["splitwise"],
        "trust_issue": "none",
        "messaged_group_outside_app": "not_stated",
        "tone": "complaint",
        "themes": [{"theme_id": theme_id, "quote": quote, "confidence": 1}],
        "expectation_text": None,
        "unmet_need": None,
        "rationale": "One short line.",
    }


class Milestone1Tests(unittest.TestCase):
    def test_schema_validation(self):
        ok, errors = validate_json(valid_tag("two friends still haven't settled up"), SCHEMA)
        self.assertTrue(ok, errors)
        bad = valid_tag("x")
        bad["tone"] = "furious"
        ok, errors = validate_json(bad, SCHEMA)
        self.assertFalse(ok)
        self.assertTrue(any("enum" in e for e in errors))

    def test_quote_normalisation(self):
        self.assertTrue(quote_in_text("i paid for everyone", "I   PAID for everyone"))
        self.assertTrue(quote_in_text("“I paid”", "'I paid'"))
        self.assertFalse(quote_in_text("we settled in cash", "We split the bill"))

    def test_verify_item_drops_invented_quote_and_unknown_theme(self):
        sample = {
            "id": "x1",
            "themes": [
                {"theme_id": "forgot_to_settle", "quote": "I paid for everyone", "confidence": 1},
                {"theme_id": "forgot_to_settle", "quote": "they promised cash tomorrow", "confidence": 1},
                {"theme_id": "made_up_theme", "quote": "I paid", "confidence": 1},
            ],
        }
        cleaned, stats = verify_item(sample, source_text="I   paid   for everyone.", known_theme_ids=tag.codebook_theme_ids(CODEBOOK))
        self.assertEqual([t["quote"] for t in cleaned["themes"]], ["I paid for everyone"])
        self.assertEqual(stats["dropped_quote_not_found"], 1)
        self.assertEqual(stats["dropped_unknown_theme"], 1)
        self.assertEqual(stats["drop_rate"], 0.6667)

    def test_five_rows_with_one_invented_quote(self):
        """5 sample rows through tag_rows; row 3's LLM output invents a quote that must be dropped."""
        rows = tag.read_input_csv(SAMPLE_CSV)
        self.assertEqual(len(rows), 5)

        invented = "they refused to pay for three whole months"
        self.assertNotIn(invented, rows[2]["text"])

        def fake_call_llm_json(**kwargs):
            # kwargs["item_id"] identifies which row is being tagged.
            row = next(r for r in rows if r["id"] == kwargs["item_id"])
            quote = invented if row["id"] == "s3" else row["text"][:25]
            data = valid_tag(quote)
            ok, errors = validate_json(data, kwargs["schema"])
            self.assertTrue(ok, errors)
            return {"ok": ok, "data": data, "error": None, "cached": False, "attempts": 1, "raw": ""}

        with mock.patch("pipeline.tag.call_llm_json", side_effect=fake_call_llm_json):
            raw_results, verified_results, summary = tag.tag_rows(
                rows,
                codebook=CODEBOOK,
                schema=SCHEMA,
                cache_dir="data/cache/test_m1",
                min_interval_s=0,
            )

        self.assertEqual(summary["items_total"], 5)
        self.assertEqual(summary["items_ok"], 5)
        self.assertEqual(summary["dropped_quote_not_found"], 1)
        self.assertEqual(summary["themes_in"], 5)
        self.assertEqual(summary["themes_kept"], 4)
        self.assertEqual(summary["drop_rate"], 0.2)

        s3 = next(r for r in verified_results if r["id"] == "s3")
        self.assertEqual(s3["verified_tag"]["themes"], [])
        # Raw output still shows what the model said; verified output has it removed.
        s3_raw = next(r for r in raw_results if r["id"] == "s3")
        self.assertEqual(s3_raw["tag"]["themes"][0]["quote"], invented)

    def test_verify_items_summary(self):
        rows = tag.read_input_csv(SAMPLE_CSV)
        text_by_id = {r["id"]: r["text"] for r in rows}
        items = [
            {"id": rows[0]["id"], "themes": [{"theme_id": "forgot_to_settle", "quote": rows[0]["text"][:30], "confidence": 1}]},
            {"id": rows[1]["id"], "themes": [{"theme_id": "forgot_to_settle", "quote": "invented line", "confidence": 1}]},
        ]
        cleaned, summary = verify_items(items, text_by_id=text_by_id, known_theme_ids=tag.codebook_theme_ids(CODEBOOK))
        self.assertEqual(summary["dropped_quote_not_found"], 1)
        self.assertEqual(summary["drop_rate"], 0.5)
        self.assertEqual(len(cleaned[0]["themes"]), 1)
        self.assertEqual(cleaned[1]["themes"], [])


if __name__ == "__main__":
    unittest.main()
