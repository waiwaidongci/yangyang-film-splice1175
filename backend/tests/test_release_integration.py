"""Service-level tests for slow-lane handoff integration (no database needed)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import slow_lane
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.domain import algorithm
from src.errors import Problem
from src.services import exports, triage
from src.enums import Verdict


def build_report(depth=1, include_sheet=True):
    result = algorithm.evaluate(sample_rows(), Parameters(max_depth=depth))
    records = result["records"]
    report = {
        "dataset_sha256": "a" * 64,
        "observations": 180,
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
        "handoff": {"eligible": True, "action": "release_scanner_routing", "review_ids": []},
        "artifact": {"columns": list(records[0]), "records": records},
    }
    if include_sheet:
        report["slow_lane_handoff"] = slow_lane.build_slow_lane_sheet(records)
    return report


REVIEW = {"verdict": Verdict.APPROVE, "note": "approved note", "reviewer": "reviewer"}


class PublicationTests(unittest.TestCase):
    def _run(self, report):
        run = {"id": "11111111-1111-1111-1111-111111111111",
               "dataset_id": "22222222-2222-2222-2222-222222222222",
               "report": report, "state": "succeeded"}
        with mock.patch.object(exports.pool, "connection") as connection, \
                mock.patch.object(exports.runs, "retrieve", return_value=run), \
                mock.patch.object(exports.reviews, "retrieve", return_value=REVIEW), \
                mock.patch.object(exports.audit, "record") as recorded:
            connection.return_value.__enter__.return_value = mock.MagicMock()
            release = exports.publication(run["id"], actor_id="actor-1")
        return release, recorded

    def test_release_contains_sheet_and_keeps_every_artifact_row(self):
        report = build_report(depth=3)
        release, recorded = self._run(report)
        self.assertEqual(len(release["artifact"]["records"]), 45)
        sheet = release["slow_lane_handoff"]
        slow_lane.assert_release_integrity(sheet)
        # No attention on a clean depth-3 run -> no audit noise.
        recorded.assert_not_called()

    def test_legacy_report_without_sheet_is_reconstructed_not_silent(self):
        report = build_report(depth=1, include_sheet=False)
        release, recorded = self._run(report)
        sheet = release["slow_lane_handoff"]
        self.assertEqual(sheet["source"], "reconstructed_from_artifact")
        self.assertGreater(sheet["counts"]["missed_slow_lane"], 0)
        # The missed films are still fully present in the artifact and sheet.
        missed = {r["id"] for r in release["artifact"]["records"]
                  if r["observed_slow_lane"] == 1 and r["route"] != "slow"}
        self.assertTrue(missed)
        self.assertEqual(missed, {e["id"] for e in sheet["slow_lane_entries"] if e["missed_slow_lane"]})
        codes = [call.args[2] for call in recorded.call_args_list]
        self.assertIn("release.attention", codes)

    def test_tampered_sheet_blocks_release_and_audits_block(self):
        report = build_report(depth=1)
        report["slow_lane_handoff"]["slow_lane_entries"] = []
        with mock.patch.object(exports.pool, "connection") as connection, \
                mock.patch.object(exports.runs, "retrieve",
                                  return_value={"id": "r", "dataset_id": "d", "report": report}), \
                mock.patch.object(exports.reviews, "retrieve", return_value=REVIEW), \
                mock.patch.object(exports.audit, "record") as recorded:
            connection.return_value.__enter__.return_value = mock.MagicMock()
            with self.assertRaises(Problem) as context:
                exports.publication("r")
        self.assertEqual(context.exception.status, 409)
        self.assertEqual(context.exception.code, "release_integrity_failed")
        self.assertEqual(recorded.call_args.args[2], "release.blocked")

    def test_release_requires_approval(self):
        run = {"id": "r", "report": build_report()}
        with mock.patch.object(exports.pool, "connection") as connection, \
                mock.patch.object(exports.runs, "retrieve", return_value=run), \
                mock.patch.object(exports.reviews, "retrieve", return_value=None):
            connection.return_value.__enter__.return_value = mock.MagicMock()
            with self.assertRaises(Problem) as context:
                exports.publication("r")
        self.assertEqual(context.exception.code, "release_not_approved")


class CsvRenderTests(unittest.TestCase):
    def test_csv_keeps_all_rows_and_marks_missed_films(self):
        import csv
        import io
        report = build_report(depth=1)
        release = {**report, "resource": "film-splices",
                   "slow_lane_handoff": report["slow_lane_handoff"],
                   "artifact": report["artifact"]}
        text = exports.render_csv(release)
        reader = csv.DictReader(io.StringIO(text))
        rows = list(reader)
        self.assertEqual(len(rows), 45)
        self.assertIn("slow_lane_handoff_state", reader.fieldnames)
        missed_ids = {r["id"] for r in report["artifact"]["records"]
                      if r["observed_slow_lane"] == 1 and r["route"] != "slow"}
        marked = {row["id"] for row in rows if row["slow_lane_handoff_state"] == "missed_slow_lane_listed"}
        self.assertEqual(marked, missed_ids)
        # Every row carries an explicit state; nothing is silently blank for listed films.
        self.assertTrue(all(row["slow_lane_handoff_state"] for row in rows))
        # Every slow-route film in the artifact is annotated in the CSV.
        slow_ids = {r["id"] for r in report["artifact"]["records"] if r["route"] == "slow"}
        annotated_slow = {row["id"] for row in rows
                          if row["slow_lane_handoff_state"] in ("slow_lane_handoff", "slow_cap_exceeded")}
        self.assertEqual(annotated_slow, slow_ids)
        # Capped-out rows carry the named overflow destination.
        capped_ids = {e["id"] for e in report["slow_lane_handoff"]["slow_lane_entries"] if e["capped_out"]}
        if capped_ids:
            for row in rows:
                if row["id"] in capped_ids:
                    self.assertEqual(row["handoff_destination"], slow_lane.OVERFLOW_DESTINATION)


class TriageTests(unittest.TestCase):
    def test_triage_matches_sheet_and_names_overflow_destination(self):
        report = build_report(depth=1)
        run = {"id": "r", "state": "succeeded", "report": report}
        with mock.patch.object(triage, "detail", return_value=run):
            page = triage.candidates("r", limit=100, offset=0)
        sheet = report["slow_lane_handoff"]
        self.assertEqual(page["review_quota"], 15)
        self.assertEqual(page["total"], sheet["counts"]["review_candidates"])
        self.assertEqual(page["checklist_count"], len(sheet["review"]["checklist"]))
        self.assertEqual(page["overflow_count"], len(sheet["review"]["overflow"]))
        returned = {item["id"]: item for item in page["items"]}
        for item in sheet["review"]["checklist"]:
            self.assertEqual(returned[item["id"]]["review_assignment"], "review_checklist")
        for item in sheet["review"]["overflow"]:
            self.assertEqual(returned[item["id"]]["destination"], slow_lane.OVERFLOW_DESTINATION)

    def test_triage_legacy_report_reconstructs(self):
        report = build_report(depth=1, include_sheet=False)
        run = {"id": "r", "state": "succeeded", "report": report}
        with mock.patch.object(triage, "detail", return_value=run):
            page = triage.candidates("r", limit=10, offset=0)
        self.assertGreater(page["total"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
