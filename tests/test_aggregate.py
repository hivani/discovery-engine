import io
import json
import unittest
from contextlib import redirect_stdout

from pipeline.aggregate import apply_corrections, build_report, render_table


def fake_row(item_id, source, relevant, themes, *, tone="complaint", group_type="unspecified", speaker_role="not_stated", dropped=0):
    tag = {
        "relevant": relevant,
        "group_type": group_type,
        "group_size": "not_stated",
        "amount_hint": "not_stated",
        "speaker_role": speaker_role,
        "stage": "not_stated",
        "settle_method": "not_stated",
        "speed_signal": "not_stated",
        "app_mentioned": ["none"],
        "trust_issue": "none",
        "messaged_group_outside_app": "not_stated",
        "tone": tone,
        "themes": [{"theme_id": t, "quote": f"q-{item_id}-{t}", "confidence": 1} for t in themes],
        "expectation_text": None,
        "unmet_need": None,
        "rationale": "r",
    }
    return {
        "id": item_id,
        "source": source,
        "text": f"text {item_id}",
        "llm_ok": True,
        "llm_cached": False,
        "llm_error": None,
        "tag": tag,
        "verified_tag": tag,
        "verify_stats": {
            "themes_in": len(themes) + dropped,
            "themes_kept": len(themes),
            "dropped_quote_not_found": dropped,
            "dropped_unknown_theme": 0,
            "drop_rate": 0.0,
        },
    }


class AggregateTests(unittest.TestCase):
    def test_counts_and_equal_weight_pooling(self):
        # Two sources with different relevant sizes to exercise equal-weight pooling.
        # Google Play relevant: 4 items. Reddit relevant: 1 item. YouTube: 0 relevant.
        rows = [
            fake_row("g1", "Google Play", True, ["t1", "t2"], tone="complaint", group_type="trip_friends", speaker_role="creator_payer"),
            fake_row("g2", "Google Play", True, ["t1"], tone="neutral", group_type="trip_friends", speaker_role="debtor"),
            fake_row("g3", "Google Play", True, ["t2"], tone="praise", group_type="family", speaker_role="creator_payer"),
            fake_row("g4", "Google Play", True, [], tone="complaint", group_type="unspecified", speaker_role="not_stated"),
            fake_row("g5", "Google Play", False, [], tone="neutral"),  # not relevant, excluded from denom
            fake_row("r1", "Reddit", True, ["t1"], tone="complaint", group_type="flatmates", speaker_role="debtor", dropped=2),
            fake_row("y1", "YouTube", False, [], tone="neutral"),
        ]
        codebook = {
            "version": "test",
            "themes": [
                {"id": "t1", "name": "Theme 1", "description": "d1"},
                {"id": "t2", "name": "Theme 2", "description": "d2"},
            ],
        }
        report = build_report(rows, codebook)
        totals = report["totals"]
        self.assertEqual(totals["items_total"], 7)
        self.assertEqual(totals["items_tagged_ok"], 7)
        self.assertEqual(totals["relevant_items"], 5)
        self.assertEqual(totals["dropped_quotes"], 2)
        self.assertEqual(totals["items_per_source_all"], {"Google Play": 5, "Reddit": 1, "YouTube": 1})
        self.assertEqual(totals["relevant_items_per_source"], {"Google Play": 4, "Reddit": 1})

        t1 = next(t for t in report["themes"] if t["theme_id"] == "t1")
        t2 = next(t for t in report["themes"] if t["theme_id"] == "t2")

        # t1: g1,g2,r1 => 3/5 overall = 60%
        self.assertEqual(t1["overall"], {"count": 3, "denom": 5, "percent": 60.0, "suppressed": False, "label": "at least 3/5 (60.0%)"})
        # source breakdown denoms are relevant-per-source; small cells (denom < 5) are suppressed
        self.assertEqual(t1["by_source"]["Google Play"], {"count": 2, "denom": 4, "percent": None, "suppressed": True, "label": "n<5 (2/4)"})
        self.assertEqual(t1["by_source"]["Reddit"], {"count": 1, "denom": 1, "percent": None, "suppressed": True, "label": "n<5 (1/1)"})
        self.assertEqual(t1["by_source"]["YouTube"], {"count": 0, "denom": 0, "percent": None, "suppressed": True, "label": "n<5 (0/0)"})
        # Equal-weight pooled uses only sources with >=8 relevant items; here none qualify.
        self.assertIsNone(t1["pooled_equal_weight_per_source"]["percent"])
        self.assertEqual(t1["pooled_equal_weight_per_source"]["excluded_sources"], ["Google Play", "Reddit", "YouTube"])

        # t2: g1,g3 => 2/5 overall = 40%; pooled also excluded (no source >=8 relevant).
        self.assertEqual(t2["overall"]["count"], 2)
        self.assertEqual(t2["overall"]["denom"], 5)
        self.assertIsNone(t2["pooled_equal_weight_per_source"]["percent"])

        # Tone/group_type/speaker_role denominators are relevant-row totals per category value.
        self.assertEqual(t1["by_tone"]["complaint"]["denom"], 3)  # g1,g4,r1
        self.assertEqual(t1["by_tone"]["complaint"]["count"], 2)   # g1,r1
        # small cells suppressed
        self.assertEqual(t1["by_group_type"]["trip_friends"], {"count": 2, "denom": 2, "percent": None, "suppressed": True, "label": "n<5 (2/2)"})
        self.assertEqual(t1["by_speaker_role"]["debtor"], {"count": 2, "denom": 2, "percent": None, "suppressed": True, "label": "n<5 (2/2)"})

        # headline block
        self.assertEqual(report["headline"]["group_type_unspecified"], {"count": 1, "denom": 5, "percent": 20.0, "suppressed": False, "label": "at least 1/5 (20.0%)"})
        self.assertEqual(report["headline"]["speaker_role_not_stated"], {"count": 1, "denom": 5, "percent": 20.0, "suppressed": False, "label": "at least 1/5 (20.0%)"})
        # tone shares overall/per source
        self.assertEqual(report["tone_shares"]["overall"]["complaint"]["count"], 3)
        self.assertEqual(report["tone_shares"]["overall"]["complaint"]["denom"], 5)
        self.assertEqual(report["tone_shares"]["by_source"]["Reddit"]["complaint"], {"count": 1, "denom": 1, "percent": None, "suppressed": True, "label": "n<5 (1/1)"})

        table = render_table(report)
        self.assertIn("AI only: at least 3/5 (60.0%)", table)
        self.assertIn("after human corrections: at least 3/5 (60.0%)", table)
        self.assertIn("excluded: too few", table)
        self.assertIn("n<5 (2/4)", table)
        self.assertIn("group_type=unspecified: at least 1/5 (20.0%)", table)
        self.assertIn("speaker_role=not_stated: at least 1/5 (20.0%)", table)
        self.assertIn("tone (overall):", table)
        self.assertIn("dropped_quotes=2", table)
        self.assertIn("rows_corrected=0", table)

    def test_failed_rows_excluded_from_relevant_denoms(self):
        rows = [
            fake_row("g1", "Google Play", True, ["t1"]),
            {**fake_row("g2", "Google Play", True, ["t1"]), "llm_ok": False, "verified_tag": None, "tag": None,
             "verify_stats": {"themes_in": 0, "themes_kept": 0, "dropped_quote_not_found": 0, "dropped_unknown_theme": 0, "drop_rate": 0.0}},
        ]
        report = build_report(rows, {"themes": [{"id": "t1", "name": "T1", "description": "d"}]})
        self.assertEqual(report["totals"]["items_total"], 2)
        self.assertEqual(report["totals"]["items_tagged_ok"], 1)
        self.assertEqual(report["totals"]["items_tag_failed"], 1)
        self.assertEqual(report["totals"]["relevant_items"], 1)
        t1 = report["themes"][0]
        self.assertEqual(t1["overall"], {"count": 1, "denom": 1, "percent": None, "suppressed": True, "label": "n<5 (1/1)"})
        self.assertEqual(t1["ai_only"], t1["overall"])
        self.assertEqual(t1["after_human_corrections"], t1["overall"])

    def test_corrections_applied_without_mutating_original(self):
        rows = [
            fake_row("g1", "Google Play", True, ["t1"], tone="complaint", group_type="unspecified", speaker_role="not_stated"),
            fake_row("g2", "Google Play", True, ["t1"], tone="neutral", group_type="unspecified", speaker_role="not_stated"),
            fake_row("r1", "Reddit", True, ["t1"], tone="neutral", group_type="unspecified", speaker_role="not_stated"),
        ]
        codebook = {"themes": [{"id": "t1", "name": "T1", "description": "d"}, {"id": "t2", "name": "T2", "description": "d2"}]}
        corrections = [
            {"id": "g1", "field": "all_theme_ids", "ai_value": "t1", "corrected_value": "t1; t2", "reason": "missed second theme"},
            {"id": "r1", "field": "relevant", "ai_value": "true", "corrected_value": "false", "reason": "not about group expense"},
        ]
        report = build_report(rows, codebook, corrections=corrections)
        # original input not mutated
        self.assertEqual([t["theme_id"] for t in rows[0]["verified_tag"]["themes"]], ["t1"])
        self.assertTrue(rows[2]["verified_tag"]["relevant"])

        self.assertEqual(report["corrections"]["rows_corrected"], 2)
        self.assertEqual(report["corrections"]["corrections_applied"], 2)
        self.assertEqual(report["totals"]["rows_corrected"], 2)

        t1 = next(t for t in report["themes"] if t["theme_id"] == "t1")
        t2 = next(t for t in report["themes"] if t["theme_id"] == "t2")
        # AI only: 3/3 relevant had t1 (denom < 5 => suppressed)
        self.assertEqual(t1["ai_only"], {"count": 3, "denom": 3, "percent": None, "suppressed": True, "label": "n<5 (3/3)"})
        # After corrections: r1 no longer relevant => denom 2, both still have t1
        self.assertEqual(t1["after_human_corrections"], {"count": 2, "denom": 2, "percent": None, "suppressed": True, "label": "n<5 (2/2)"})
        # t2 added to g1 only
        self.assertEqual(t2["ai_only"], {"count": 0, "denom": 3, "percent": None, "suppressed": True, "label": "n<5 (0/3)"})
        self.assertEqual(t2["after_human_corrections"], {"count": 1, "denom": 2, "percent": None, "suppressed": True, "label": "n<5 (1/2)"})

        table = render_table(report)
        self.assertIn("rows_corrected=2", table)
        self.assertIn("AI only: n<5 (0/3)", table)
        self.assertIn("after human corrections: n<5 (1/2)", table)

    def test_apply_corrections_supports_speaker_role_and_main_theme(self):
        rows = [fake_row("g1", "Google Play", True, ["t1"], speaker_role="not_stated")]
        corrections = [
            {"id": "g1", "field": "speaker_role", "ai_value": "not_stated", "corrected_value": "creator_payer", "reason": "clear from text"},
            {"id": "g1", "field": "main_theme_id", "ai_value": "t1", "corrected_value": "t2", "reason": "better fit"},
        ]
        corrected, info = apply_corrections(rows, corrections)
        self.assertEqual(info["rows_corrected"], 1)
        self.assertEqual(corrected[0]["verified_tag"]["speaker_role"], "creator_payer")
        self.assertEqual([t["theme_id"] for t in corrected[0]["verified_tag"]["themes"]], ["t2"])
        # original unchanged
        self.assertEqual(rows[0]["verified_tag"]["speaker_role"], "not_stated")


if __name__ == "__main__":
    unittest.main()
