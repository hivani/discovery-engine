import csv
import json
import unittest
from pathlib import Path

from pipeline.collect_youtube import extract_video_id, parse_comment_threads, write_csv


FIXTURE = Path("tests/fixtures/youtube_commentthreads_sample.json")


class CollectYouTubeTests(unittest.TestCase):
    def test_extract_video_id(self):
        self.assertEqual(extract_video_id("https://www.youtube.com/watch?v=abcDEF12345"), "abcDEF12345")
        self.assertEqual(extract_video_id("https://youtu.be/abcDEF12345"), "abcDEF12345")
        self.assertEqual(extract_video_id("abcDEF12345"), "abcDEF12345")
        self.assertIsNone(extract_video_id("# comment"))

    def test_parse_comment_threads_excludes_author_fields(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        comments, next_token = parse_comment_threads(payload)
        self.assertEqual(next_token, "TOKEN2")
        self.assertEqual(len(comments), 2)
        self.assertEqual(comments[0]["published_at"], "2026-04-01T12:00:00Z")
        self.assertIn("splitwise", comments[0]["text"].lower())
        # No author fields in parsed output
        for c in comments:
            self.assertNotIn("author", c)
            self.assertEqual(set(c.keys()), {"published_at", "text"})
        blob = json.dumps(comments)
        self.assertNotIn("PERSON_A", blob)
        self.assertNotIn("PERSON_B", blob)
        self.assertNotIn("authorChannelUrl", blob)

    def test_write_csv_schema(self):
        rows = [
            {"id": "yt_abcDEF12345_1", "source": "YouTube", "url": "https://www.youtube.com/watch?v=abcDEF12345", "date": "2026-04-01", "text": "hello"},
        ]
        out = Path("/tmp/yt_test.csv")
        n = write_csv(rows, out)
        self.assertEqual(n, 1)
        with out.open(newline="", encoding="utf-8") as f:
            r = list(csv.DictReader(f))
        self.assertEqual(list(r[0].keys()), ["id", "source", "url", "date", "text"])


if __name__ == "__main__":
    unittest.main()
