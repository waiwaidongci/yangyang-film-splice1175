"""Tests for the slow-lane shift handoff sheet and its release integration."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import slow_lane
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.domain import algorithm


def record(row_id, probability, observed, route=None):
    return {
        "id": row_id,
        "probability_slow_lane": round(probability, 6),
        "route": route or ("slow" if probability >= 0.5 else "standard"),
        "observed_slow_lane": observed,
        "review": bool(0.3 <= probability <= 0.7 or (observed and probability < 0.5)),
    }


class SheetPolicyTests(unittest.TestCase):
    def test_cap_limits_slow_count_to_twice_observed(self):
        # 3 observed slow films, 10 predicted slow -> cap 6, 4 capped out.
        records = [record(f"slow-{i:02d}", 0.9 - i * 0.01, 0) for i in range(10)]
        records += [record(f"obs-{i:02d}", 0.2, 1) for i in range(3)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        counts = sheet["counts"]
        self.assertEqual(counts["observed_slow_lane"], 3)
        self.assertEqual(counts["model_slow_route"], 10)
        self.assertEqual(sheet["policy"]["slow_lane_cap"], 6)
        self.assertEqual(counts["reported_slow_lane"], 6)
        self.assertEqual(counts["capped_out_slow_route"], 4)
        self.assertLessEqual(counts["reported_slow_lane"], 2 * counts["observed_slow_lane"])
        capped = [e for e in sheet["slow_lane_entries"] if e["capped_out"]]
        self.assertEqual({e["id"] for e in capped}, {f"slow-{i:02d}" for i in range(6, 10)})
        self.assertTrue(all(e["destination"] == slow_lane.OVERFLOW_DESTINATION for e in capped))
        codes = [item["code"] for item in sheet["attention"]]
        self.assertIn("slow_lane_cap_exceeded", codes)
        slow_lane.assert_release_integrity(sheet)

    def test_missed_slow_lane_films_never_dropped(self):
        # Cap of zero (no observed slow routes predicted) but 4 missed films.
        records = [record(f"std-{i:02d}", 0.1 + i * 0.02, 0) for i in range(8)]
        records += [record(f"miss-{i:02d}", 0.2 + i * 0.02, 1) for i in range(4)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        counts = sheet["counts"]
        self.assertEqual(counts["observed_slow_lane"], 4)
        self.assertEqual(counts["model_slow_route"], 0)
        self.assertEqual(counts["reported_slow_lane"], 0)
        self.assertEqual(counts["missed_slow_lane"], 4)
        entries = sheet["slow_lane_entries"]
        self.assertEqual({e["id"] for e in entries}, {f"miss-{i:02d}" for i in range(4)})
        self.assertTrue(all(e["missed_slow_lane"] for e in entries))
        self.assertTrue(all(not e["handed_to_slow_lane"] for e in entries))
        # Every missed film must also be on the review checklist.
        checklist_ids = {item["id"] for item in sheet["review"]["checklist"]}
        self.assertEqual(checklist_ids, {f"miss-{i:02d}" for i in range(4)})
        self.assertIn("missed_slow_lane_films", [a["code"] for a in sheet["attention"]])
        slow_lane.assert_release_integrity(sheet)

    def test_review_quota_is_fifteen_with_named_overflow(self):
        # 18 boundary-score films -> 15 checklist seats, 3 with a destination.
        records = [record(f"bnd-{i:02d}", 0.45 + (i % 5) * 0.01, 0) for i in range(18)]
        records += [record("anchor-0", 0.05, 1), record("anchor-1", 0.95, 1),
                    record("anchor-2", 0.02, 0), record("anchor-3", 0.98, 0),
                    record("anchor-4", 0.1, 0)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        review = sheet["review"]
        self.assertEqual(review["quota"], 15)
        self.assertEqual(len(review["checklist"]), 15)
        self.assertEqual(len(review["overflow"]), sheet["counts"]["review_candidates"] - 15)
        self.assertTrue(all(item["destination"] == slow_lane.OVERFLOW_DESTINATION for item in review["overflow"]))
        ranks = [item["rank"] for item in review["checklist"] + review["overflow"]]
        self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
        self.assertIn("review_quota_overflow", [a["code"] for a in sheet["attention"]])
        slow_lane.assert_release_integrity(sheet)

    def test_missed_films_outrank_overflow_for_review_seats(self):
        # 14 ordinary boundary films plus 4 missed films = 18 candidates;
        # the four missed films must all hold one of the 15 seats.
        records = [record(f"bnd-{i:02d}", 0.5, 0) for i in range(14)]
        records += [record(f"miss-{i:02d}", 0.2, 1) for i in range(4)]
        records += [record("plain-0", 0.05, 0), record("plain-1", 0.95, 0)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        checklist_ids = {item["id"] for item in sheet["review"]["checklist"]}
        self.assertTrue({f"miss-{i:02d}" for i in range(4)} <= checklist_ids)
        self.assertEqual(len(checklist_ids), 15)
        self.assertEqual(len(sheet["review"]["overflow"]), 3)

    def test_integrity_check_rejects_tampered_sheet(self):
        records = [record(f"miss-{i:02d}", 0.2, 1) for i in range(3)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        tampered = {**sheet, "slow_lane_entries": sheet["slow_lane_entries"][:1]}
        with self.assertRaises(ValueError):
            slow_lane.assert_release_integrity(tampered)
        bad_quota = {**sheet, "review": {**sheet["review"],
                                         "checklist": sheet["review"]["checklist"] * 6}}
        with self.assertRaises(ValueError):
            slow_lane.assert_release_integrity(bad_quota)
        with self.assertRaises(ValueError):
            slow_lane.assert_release_integrity({"counts": {}})

    def test_no_observed_slow_lane_caps_report_to_zero(self):
        records = [record(f"s-{i:02d}", 0.7 + i * 0.01, 0) for i in range(6)]
        records += [record(f"n-{i:02d}", 0.1, 0) for i in range(10)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        counts = sheet["counts"]
        self.assertEqual(counts["observed_slow_lane"], 0)
        self.assertEqual(counts["reported_slow_lane"], 0)
        self.assertEqual(counts["capped_out_slow_route"], 6)
        # Nothing is silently published: every capped film remains listed.
        self.assertEqual(counts["sheet_entries"], 6)
        self.assertTrue(all(e["capped_out"] for e in sheet["slow_lane_entries"]))
        slow_lane.assert_release_integrity(sheet)

    def test_cap_takes_precedence_but_keeps_missed_films(self):        # 8 observed slow films; only 2 predicted slow, both false alarms on
        # standard-label films. No cap event, but missed films still listed.
        records = [record("p-0", 0.9, 0), record("p-1", 0.8, 0)]
        records += [record(f"m-{i}", 0.1, 1) for i in range(8)]
        sheet = slow_lane.build_slow_lane_sheet(records)
        self.assertEqual(sheet["counts"]["reported_slow_lane"], 2)
        self.assertEqual(sheet["counts"]["capped_out_slow_route"], 0)
        self.assertEqual(sheet["counts"]["missed_slow_lane"], 8)
        self.assertEqual(sheet["counts"]["sheet_entries"], 10)


class FixtureDeterminismTests(unittest.TestCase):
    def setUp(self):
        self.rows = sample_rows()
        self.assertEqual(len(self.rows), 180)

    def test_holdout_is_45_and_sheet_matches_records(self):
        result = algorithm.evaluate(self.rows, Parameters())
        self.assertEqual(len(result["records"]), 45)
        sheet = slow_lane.build_slow_lane_sheet(result["records"])
        self.assertEqual(sheet["counts"]["holdout_films"], 45)
        observed_slow = sum(1 for r in result["records"] if r["observed_slow_lane"] == 1)
        self.assertEqual(sheet["counts"]["observed_slow_lane"], observed_slow)
        self.assertLessEqual(
            sheet["counts"]["reported_slow_lane"], 2 * sheet["counts"]["observed_slow_lane"],
        )
        # Every missed film in the artifact is represented on the sheet.
        missed = {r["id"] for r in result["records"]
                  if r["observed_slow_lane"] == 1 and r["route"] != "slow"}
        listed = {e["id"] for e in sheet["slow_lane_entries"] if e["missed_slow_lane"]}
        self.assertEqual(missed, listed)
        slow_lane.assert_release_integrity(sheet)

    def test_retry_with_same_parameters_is_identical(self):
        first = algorithm.evaluate(self.rows, Parameters(max_depth=1))
        second = algorithm.evaluate(sample_rows(), Parameters(max_depth=1))
        self.assertEqual(
            [(r["id"], r["route"], r["probability_slow_lane"], r["review"]) for r in first["records"]],
            [(r["id"], r["route"], r["probability_slow_lane"], r["review"]) for r in second["records"]],
        )
        sheet_a = slow_lane.build_slow_lane_sheet(first["records"])
        sheet_b = slow_lane.build_slow_lane_sheet(second["records"])
        self.assertEqual(sheet_a["fingerprint_sha256"], sheet_b["fingerprint_sha256"])
        self.assertEqual(sheet_a["counts"], sheet_b["counts"])
        self.assertEqual(
            [(e["id"], e["handed_to_slow_lane"], e["destination"]) for e in sheet_a["slow_lane_entries"]],
            [(e["id"], e["handed_to_slow_lane"], e["destination"]) for e in sheet_b["slow_lane_entries"]],
        )

    def test_depth_one_fixture_lists_every_missed_film(self):
        result = algorithm.evaluate(self.rows, Parameters(max_depth=1))
        sheet = slow_lane.build_slow_lane_sheet(result["records"])
        missed_ids = {r["id"] for r in result["records"]
                      if r["observed_slow_lane"] == 1 and r["route"] == "standard"}
        self.assertGreater(len(missed_ids), 0)
        self.assertEqual(
            missed_ids,
            {e["id"] for e in sheet["slow_lane_entries"] if e["missed_slow_lane"]},
        )
        self.assertEqual(
            missed_ids,
            {item["id"] for item in sheet["review"]["checklist"] if item["missed_slow_lane"]},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
