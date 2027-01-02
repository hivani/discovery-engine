import csv
import json
import unittest
from pathlib import Path

from pipeline.make_golden_sample import (
    load_codebook,
    load_exclude_ids,
    relevant_rows_only,
    select_golden_sample,
    write_codebook_md,
    write_golden_blind,
    write_golden_template,
)


def make_rows():
    rows = []
    # 10 google, 6 reddit, 4 youtube => total 20 (mirrors min-per-source constraint logic)
    for i in range(10):
        rows.append({"id": f"P{i:03}", "source": "Google Play", "text": f"gp text {i}", "tag": {"relevant": True}})
    for i in range(6):
        rows.append({"id": f"R{i:03}", "source": "Reddit", "text": f"rd text {i}", "tag": {"relevant": True}})
    for i in range(4):
        rows.append({"id": f"Y{i:03}", "source": "YouTube", "text": f"yt text {i}", "tag": {"relevant": True}})
    return rows


class MakeGoldenSampleTests(unittest.TestCase):
    def test_fixed_seed_and_min_per_source(self):
        rows = make_rows()
        a = select_golden_sample(rows, n=12, seed=42, min_per_source=2)
        b = select_golden_sample(rows, n=12, seed=42, min_per_source=2)
        self.assertEqual([r["id"] for r in a], [r["id"] for r in b])
        self.assertEqual(len(a), 12)
        by_source = {}
        for r in a:
            by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        self.assertGreaterEqual(by_source.get("Google Play", 0), 2)
        self.assertGreaterEqual(by_source.get("Reddit", 0), 2)
        self.assertGreaterEqual(by_source.get("YouTube", 0), 2)
        # no duplicates
        self.assertEqual(len({r["id"] for r in a}), 12)

    def test_min_per_source_impossible_when_source_too_small(self):
        rows = make_rows()
        # Add a tiny source with 1 row; min_per_source=2 cannot be satisfied for it.
        rows.append({"id": "B001", "source": "Blog", "text": "blog", "tag": {"relevant": True}})
        selected = select_golden_sample(rows, n=10, seed=7, min_per_source=2)
        by_source = {}
        for r in selected:
            by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        # Blog has only 1 row total, so it can contribute at most 1.
        self.assertEqual(by_source.get("Blog", 0), 1)
        self.assertGreaterEqual(by_source.get("Google Play", 0), 2)

    def test_writes_blind_and_template(self):
        rows = make_rows()[:5]
        selected = select_golden_sample(rows, n=3, seed=1, min_per_source=1)
        tmp = Path("/tmp/discovery-engine-golden-test")
        blind = tmp / "blind.csv"
        template = tmp / "template.csv"
        md = tmp / "codebook.md"
        write_golden_blind(selected, blind)
        write_golden_template(selected, template)
        write_codebook_md({"themes": [{"id": "t1", "name": "T1", "description": "desc"}]}, md)

        with blind.open(newline="", encoding="utf-8") as f:
            r = list(csv.DictReader(f))
        self.assertEqual(list(r[0].keys()), ["id", "source", "text"])
        self.assertEqual(len(r), 3)

        with template.open(newline="", encoding="utf-8") as f:
            r = list(csv.DictReader(f))
        self.assertEqual(list(r[0].keys()), ["id", "relevant", "main_theme_id", "all_theme_ids", "group_type", "speaker_role", "notes"])
        self.assertTrue(all(v == "" for k, v in r[0].items() if k != "id"))
        self.assertIn("`t1` (T1): desc", md.read_text(encoding="utf-8"))


    def test_exclude_ids_and_relevant_only_filter(self):
        rows = make_rows()
        tagged = [{**r, "llm_ok": True, "verified_tag": {"relevant": i % 2 == 0}} for i, r in enumerate(rows)]
        pool = relevant_rows_only(tagged)
        self.assertEqual(len(pool), 10)
        tmp = Path("/tmp/discovery-engine-golden-exclude-test")
        tmp.mkdir(parents=True, exist_ok=True)
        excl = tmp / "corrections.csv"
        excl.write_text("id,field,ai_value,corrected_value,reason\nP000,group_type,x,y,r\n", encoding="utf-8")
        self.assertEqual(load_exclude_ids(excl), {"P000"})
        sel = select_golden_sample(pool, n=5, seed=42, min_per_source=1, exclude_ids={"P000"})
        self.assertNotIn("P000", [r["id"] for r in sel])
        self.assertEqual(len(sel), 5)


if __name__ == "__main__":
    unittest.main()
