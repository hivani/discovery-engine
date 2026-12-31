import unittest

from pipeline.clean import clean_rows


def row(item_id, source, date):
    return {"id": item_id, "source": source, "url": "", "date": date, "text": f"unique text {item_id}"}


class CleanDateWindowTests(unittest.TestCase):
    def test_window_applies_only_to_google_play_and_apple(self):
        rows = [
            row("gp_in", "Google Play", "2026-06-01"),
            row("gp_old", "Google Play", "2025-12-31"),
            row("gp_bad", "Google Play", "2y ago"),
            row("apple_in", "Apple App Store", "2026-06-01"),
            row("apple_old", "Apple App Store", "2025-12-31"),
            row("apple_bad", "Apple App Store", "not a date"),
            row("reddit_old", "Reddit", "2020-01-01"),
            row("youtube_old", "YouTube", "2019-05-05"),
            row("blog_old", "blog", "2018-03-03"),
            row("reddit_bad", "Reddit", "2y ago"),
        ]
        cleaned, report = clean_rows(rows, date_from="2026-01-01", date_to="2026-12-31")
        self.assertEqual(
            [r["id"] for r in cleaned],
            ["gp_in", "apple_in", "reddit_old", "youtube_old", "blog_old", "reddit_bad"],
        )
        self.assertEqual(report["dropped_out_of_range"], 4)
        self.assertEqual(report["dropped_date_by_source"], {"Google Play": 2, "Apple App Store": 2})

    def test_no_window_keeps_everything(self):
        rows = [row("gp", "Google Play", "2025-01-01"), row("rd", "Reddit", "2y ago")]
        cleaned, report = clean_rows(rows)
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(report["dropped_out_of_range"], 0)
        self.assertEqual(report["dropped_date_by_source"], {})


if __name__ == "__main__":
    unittest.main()
