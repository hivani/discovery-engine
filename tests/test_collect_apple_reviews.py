import csv
import json
import unittest
from pathlib import Path

from pipeline.collect_apple_reviews import parse_review_entries, write_csv


FIXTURE = Path("tests/fixtures/apple_reviews_sample.json")


class CollectAppleReviewsTests(unittest.TestCase):
    def test_parse_review_entries_ignores_metadata_and_author(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        reviews = parse_review_entries(payload)
        self.assertEqual(len(reviews), 2)
        self.assertEqual(reviews[0]["title"], "Very useful")
        self.assertEqual(reviews[0]["body"], "Split with friends worked well on our trip.")
        self.assertEqual(reviews[0]["date"], "2026-03-10")
        # author fields must not be present in parsed output
        self.assertNotIn("author", reviews[0])
        self.assertNotIn("SHOULD_NOT_BE_STORED", str(reviews[0]))

    def test_write_csv_no_personal_fields(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        reviews = parse_review_entries(payload)
        out = Path("/tmp/apple_test_out.csv")
        n = write_csv(reviews, out_path=out, app_id="123456789", label="gpay")
        self.assertEqual(n, 2)
        with out.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0].keys()), ["id", "source", "url", "date", "text"])
        self.assertEqual(rows[0]["id"], "apple_gpay_1")
        self.assertEqual(rows[0]["source"], "Apple App Store")
        self.assertEqual(rows[0]["url"], "https://apps.apple.com/in/app/id123456789")
        self.assertEqual(rows[0]["date"], "2026-03-10")
        self.assertEqual(rows[0]["text"], "Very useful. Split with friends worked well on our trip.")
        # ensure no author/name leaked
        blob = out.read_text(encoding="utf-8")
        self.assertNotIn("SHOULD_NOT_BE_STORED", blob)
        self.assertNotIn("PERSON_NAME", blob)
        self.assertNotIn("author", blob.lower().split("text")[0])  # header check


if __name__ == "__main__":
    unittest.main()
