import unittest

from pipeline.eval_golden import evaluate, repeatability


def _row(theme):
    return {"id": "A", "verified_tag": {"relevant": True, "group_type": "unspecified",
            "speaker_role": "not_stated", "themes": [{"theme_id": theme}]}}


LABEL = {"id": "A", "relevant": "yes", "main_theme_id": "x", "all_theme_ids": "x",
         "group_type": "unspecified", "speaker_role": "not_stated"}


class EvalGoldenTests(unittest.TestCase):
    def test_match_and_mismatch(self):
        self.assertEqual(evaluate([LABEL], [_row("x")], {"x", "y"})["failures"], [])
        self.assertEqual(evaluate([LABEL], [_row("y")], {"x", "y"})["matches"]["main_theme_id"], 0)

    def test_blank_label_rejected(self):
        with self.assertRaises(ValueError):
            evaluate([{**LABEL, "group_type": ""}], [_row("x")], {"x"})

    def test_repeatability(self):
        self.assertEqual(repeatability([[_row("x")], [_row("y")]], ["A"])["identical"], 0)


if __name__ == "__main__":
    unittest.main()
