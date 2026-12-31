import unittest
from pathlib import Path

from pipeline.check_raw import validate_dir


class CheckRawTests(unittest.TestCase):
    def test_validate_dir_flags_issues(self):
        d = Path('/tmp/check_raw_test')
        d.mkdir(parents=True, exist_ok=True)
        (d / 'a.csv').write_text('id,source,url,date,text\n1,Reddit,u,2026-01-01,hello\n2,Reddit,u,2026-01-01,hello\n', encoding='utf-8')
        (d / 'b.csv').write_text('id,source,url,date,text\n2,YouTube,u,2026-1-1,has u/foo mention\n3,YouTube,u,2026-01-02,\n', encoding='utf-8')
        report = validate_dir(d)
        self.assertEqual(report['total_rows'], 4)
        probs = '\n'.join(report['problems'])
        self.assertIn("duplicate id '2'", probs)
        self.assertIn("bad date '2026-1-1'", probs)
        self.assertIn('empty text', probs)
        self.assertIn('contains mention/handle-like token', probs)
        self.assertEqual(report['source_totals']['Reddit'], 2)
        self.assertEqual(report['source_totals']['YouTube'], 2)

    def test_validate_dir_ok(self):
        d = Path('/tmp/check_raw_ok')
        d.mkdir(parents=True, exist_ok=True)
        (d / 'a.csv').write_text('id,source,url,date,text\nA1,Blog,https://x,2026-01-01,plain text\n', encoding='utf-8')
        report = validate_dir(d)
        self.assertEqual(report['total_problems'], 0)


if __name__ == '__main__':
    unittest.main()
