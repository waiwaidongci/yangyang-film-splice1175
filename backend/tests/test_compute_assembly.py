"""Compute worker assembly tests with the database boundary mocked out."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain.fixture import sample_rows
from src.services import compute


class ComputeAssemblyTests(unittest.TestCase):
    def _job(self):
        return {
            "id": "11111111-1111-1111-1111-111111111111",
            "dataset_id": "22222222-2222-2222-2222-222222222222",
            "parameters": {"max_depth": 1},
            "claim_token": "token",
            "attempts": 1,
            "created_by": "actor-1",
        }

    def _process(self):
        dataset = {"rows": sample_rows(), "checksum": "b" * 64, "row_count": 180}
        captured = {}

        def fake_finish(_conn, run_id, token, report, failure):
            captured["report"] = report
            captured["failure"] = failure
            return {"id": run_id}

        connections = [mock.MagicMock(), mock.MagicMock()]
        with mock.patch.object(compute.pool, "connection") as connection, \
                mock.patch.object(compute.runs, "claim", side_effect=[self._job(), None]), \
                mock.patch.object(compute.datasets, "retrieve", return_value=dataset), \
                mock.patch.object(compute.runs, "finish", side_effect=fake_finish), \
                mock.patch.object(compute.audit, "record"):
            connection.return_value.__enter__.side_effect = connections
            self.assertTrue(compute.process_one())
        return captured

    def test_report_carries_consistent_slow_lane_sheet(self):
        captured = self._process()
        self.assertIsNone(captured["failure"])
        report = captured["report"]
        sheet = report["slow_lane_handoff"]
        self.assertEqual(sheet["source"], "computed")
        self.assertEqual(sheet["counts"]["holdout_films"], len(report["artifact"]["records"]))
        self.assertEqual(report["observations"], 180)
        # Artifact schema stays backward compatible.
        self.assertEqual(
            report["artifact"]["columns"],
            ["id", "probability_slow_lane", "route", "observed_slow_lane", "review"],
        )

    def test_retry_produces_identical_sheet(self):
        first = self._process()["report"]["slow_lane_handoff"]
        second = self._process()["report"]["slow_lane_handoff"]
        self.assertEqual(first["fingerprint_sha256"], second["fingerprint_sha256"])
        self.assertEqual(first["counts"], second["counts"])
        self.assertEqual(
            [(e["id"], e["route"], e["handed_to_slow_lane"], e["destination"])
             for e in first["slow_lane_entries"]],
            [(e["id"], e["route"], e["handed_to_slow_lane"], e["destination"])
             for e in second["slow_lane_entries"]],
        )
        self.assertEqual(
            [i["id"] for i in first["review"]["checklist"]],
            [i["id"] for i in second["review"]["checklist"]],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
