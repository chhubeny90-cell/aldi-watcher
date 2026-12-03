"""Standard-library tests; also discovered by the repository's pytest suite."""
from pathlib import Path
import json
import unittest

from scripts.refill_offline import run_suite, unique_json_object


class OfflineRefillTests(unittest.TestCase):
    def test_ten_acceptance_cases(self):
        suite = json.loads(Path(__file__).with_name("refill_offline_cases.json").read_text(
            encoding="utf-8"), object_pairs_hook=unique_json_object)
        results = run_suite(suite)
        self.assertEqual([x["case"] for x in results], [f"{i:02}" for i in range(1, 11)])
        for case in results:
            with self.subTest(case=case["case"]):
                self.assertTrue(case["executed"])
                self.assertTrue(case["passed"], case)
                for attempt in case["attempts"]:
                    self.assertTrue(attempt["actual"]["simulation_only"])
                    self.assertFalse(attempt["actual"]["live_booking_performed"])
        replay = results[7]["attempts"]
        self.assertEqual(replay[0]["input"]["event_id"], replay[1]["input"]["event_id"])
        self.assertEqual(sum(r["actual"]["simulated_action"] is not None for r in replay), 1)
        self.assertEqual(replay[1]["actual"]["reason_code"], "already_processed")

    def test_duplicate_json_keys_not_silently_overwritten(self):
        with self.assertRaises(ValueError):
            json.loads('{"price": "7.00", "price": "0.00"}',
                       object_pairs_hook=unique_json_object)

    def test_no_unmarked_suite(self):
        with self.assertRaises(ValueError):
            run_suite({"cases": [{}]})


if __name__ == "__main__":
    unittest.main()
