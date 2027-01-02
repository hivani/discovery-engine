import csv
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from pipeline.survey_summary import summarise_rows

HEADERS = [
    "In the last 3 months, have you shared expenses in a group?",
    "1. What kind of group do you usually split expenses with?",
    "2. How many people are in that group?",
    "3. How do you usually settle shared expenses in your group?",
    "4. How long does it usually take to fully settle a shared expense?",
    "5. Do you fully trust the balance shown in the app?",
    "6. Why do shared expenses settle slowly? Select all that apply",
    "7. Do you feel awkward asking others to pay?",
    "8. Do you pay outside the app (cash, UPI, WhatsApp)?",
    "9. Have you checked who else paid for a shared item?",
    "10. Anything else you want to tell us?",
]

FAST = ["Same day", "1 to 3 days", "4 to 7 days"]
SLOW = ["8 to 14 days", "15 to 30 days", "More than a month", "Still not fully paid"]


def make_rows():
    rows = []
    for i in range(12):
        bucket = "fast" if i < 6 else ("slow" if i < 10 else "unsure")
        timeline = FAST[i % 3] if bucket == "fast" else (SLOW[i % 4] if bucket == "slow" else "Not sure")
        rows.append({
            HEADERS[0]: "Yes" if i < 12 else "No",
            HEADERS[1]: "Trip with friends" if i % 2 == 0 else "Flatmates",
            HEADERS[2]: "3-4" if i % 2 == 0 else "5-6",
            HEADERS[3]: "One person pays, others transfer via UPI",
            HEADERS[4]: timeline,
            HEADERS[5]: "Fully trust" if i < 10 else "Not sure",
            HEADERS[6]: "No money at that time; awkward to ask" if bucket == "slow" else "",
            HEADERS[7]: ["Yes", "Sometimes", "No"][i % 3],
            HEADERS[8]: "Yes" if i % 2 == 0 else "No",
            HEADERS[9]: "Yes" if i % 3 == 0 else "No",
            HEADERS[10]: "Please send a reminder notification next time" if i % 4 == 0 else "All good",
        })
    # screened-out rows
    for i in range(3):
        rows.append({HEADERS[0]: "No", HEADERS[4]: SLOW[0]})
    return rows


class SurveySummaryTests(unittest.TestCase):
    def test_qualified_filter_and_required_keys(self):
        rows = make_rows()
        res = summarise_rows(rows, HEADERS)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["qualified_n"], 12)
        self.assertEqual(res["timeline"]["fast"]["count"], 6)
        self.assertEqual(res["timeline"]["slow"]["count"], 4)
        self.assertEqual(res["timeline"]["unsure"]["count"], 2)
        required = (
            "qualified_n", "timeline", "usual_pattern", "trust_distribution", "barriers_among_slow",
            "awkward", "group_type", "group_size", "speed_by_group_size", "speed_by_usual_pattern",
            "outside_payment_marked", "checked_who_else_paid", "free_text_keyword_counts",
        )
        for k in required:
            self.assertIn(k, res)
        self.assertEqual(res["barriers_among_slow"]["saw_question"]["count"], 4)
        self.assertEqual(res["barriers_among_slow"]["counts"]["no_money_at_that_time"]["count"], 4)
        self.assertEqual(res["barriers_among_slow"]["counts"]["awkward_to_ask_or_be_asked"]["count"], 4)
        self.assertIn("denom", res["awkward"]["among_slow"]["yes"])
        # every figure carries a denominator
        self.assertEqual(res["awkward"]["overall"]["yes"]["denom"], 12)
        self.assertEqual(res["speed_by_group_size"]["3-4"]["denom"], 6)
        self.assertEqual(res["speed_by_group_size"]["3-4"]["fast"]["denom"], 6)
        # free text never published; only approximate keyword counts
        blob = json.dumps(res)
        self.assertNotIn("Please send a reminder notification next time", blob)
        self.assertNotIn("All good", blob)
        self.assertIn("keyword count, approximate", blob)
        self.assertEqual(res["free_text_keyword_counts"]["mentions_remind"]["count"], 3)
        self.assertEqual(res["free_text_keyword_counts"]["mentions_notif"]["count"], 3)

    def test_n_under_5_in_crosstab_cells(self):
        rows = make_rows()[:6]  # 6 qualified, fast only
        res = summarise_rows(rows, HEADERS)
        cell = res["speed_by_group_size"]["3-4"]["slow"]
        self.assertTrue(cell["suppressed"])
        self.assertIn("n<5", cell["label"])
        self.assertIsNone(cell["percent"])

    def test_error_when_required_columns_not_matched(self):
        res = summarise_rows([{"a": "free text answer without yes or no"}], ["a"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["qualified_n"], "pending")
        self.assertIn("missing_roles", res)
        self.assertIn("screener", res["missing_roles"])
        # must name the unmatched columns/roles clearly
        self.assertIn("screener", res["reason"])

    def test_google_forms_export_headers_and_utf8sig_numbered_matching(self):
        # Mimics a Google Forms export: Timestamp first, numbered Qs, smart quotes/spaces.
        headers = [
            "Timestamp",
            "In the last 3 months, have you shared at least one expense with a group (friends, flatmates, family, partner or colleagues)?",
            "1. What kind of group was it? ",
            "2. How many people were in the group (including you)?",
            "3. Roughly what was the total amount?",
            "4. Who paid upfront?",
            "5. How did the group keep track of who owed what?",
            "6. If an app was used, who added the expense to it?",
            "7. How did people settle up? (select all that apply)",
            "8. If someone paid outside the app, was it marked as paid in the app?",
            "9. How long did it take until everyone had paid their share?",
            "10. What kept it from being fully settled sooner? (choose up to 3)",
            "11. Before paying or following up, what did you check? (select all that apply)",
            "12. How much did you trust the balance shown?",
            "13. Did anything make you doubt the balance? (optional)",
            "14. Did anyone message the group about money owed?",
            "15. Did anything about this balance feel awkward to bring up?",
            "16. What would have made this settle sooner?",
            "17. In your groups in general, balances are usually settled:  ",  # trailing spaces
        ]
        # 8 fictional rows total: 6 qualified (Yes), 2 screened out (No)
        rows = []
        def row(yes, timeline, awkward, barriers=""):
            return {
                headers[0]: "2027/01/01 10:00:00",
                headers[1]: "Yes" if yes else "No",
                headers[2]: "Trip with friends",
                headers[3]: "3-4",
                headers[4]: "₹1,000–₹5,000",
                headers[5]: "I paid",
                headers[6]: "Splitwise",
                headers[7]: "Me",
                headers[8]: "UPI",
                headers[9]: "Yes",
                headers[10]: timeline,
                headers[11]: barriers,
                headers[12]: "Checked the app balance",
                headers[13]: "Fully trust",
                headers[14]: "",
                headers[15]: "No",
                headers[16]: awkward,
                headers[17]: "A reminder would help",
                headers[18]: "Within a week",
            }
        rows.append(row(True, "Same day", "No"))
        rows.append(row(True, "1 to 3 days", "No"))
        rows.append(row(True, "4 to 7 days", "Sometimes"))
        rows.append(row(True, "8 to 14 days", "Yes", "No money at that time; awkward to ask"))
        rows.append(row(True, "More than a month", "Yes", "Forgot"))
        rows.append(row(True, "Not sure", "No"))
        rows.append(row(False, "Still not fully paid", "Yes"))
        rows.append(row(False, "1 to 3 days", "No"))

        res = summarise_rows(rows, headers)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["qualified_n"], 6)
        self.assertEqual(res["timeline"]["fast"]["count"], 3)
        self.assertEqual(res["timeline"]["slow"]["count"], 2)
        self.assertEqual(res["timeline"]["unsure"]["count"], 1)
        # denominators present
        self.assertEqual(res["awkward"]["overall"]["yes"]["denom"], 6)
        self.assertEqual(res["barriers_among_slow"]["saw_question"]["count"], 2)
        # no free text leaked
        blob = json.dumps(res)
        self.assertNotIn("A reminder would help", blob)
        self.assertNotIn("2027/01/01", blob)


if __name__ == "__main__":
    unittest.main()
