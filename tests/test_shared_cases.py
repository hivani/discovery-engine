import json
import unittest
from pathlib import Path

from pipeline.clean import mask_text
from pipeline.verify_quotes import quote_in_text

CASES = json.loads(Path("tests/shared_cases.json").read_text(encoding="utf-8"))


class SharedCasesTests(unittest.TestCase):
    def test_masking_parity_cases(self):
        for case in CASES["masking"]:
            with self.subTest(case=case["id"], label=case["label"]):
                actual, _ = mask_text(case["input"])
                self.assertEqual(actual, case["expected"])

    def test_quote_check_parity_cases(self):
        for case in CASES["quotes"]:
            with self.subTest(case=case["id"], label=case["label"]):
                self.assertEqual(quote_in_text(case["quote"], case["text"]), case["expected"])


if __name__ == "__main__":
    unittest.main()
