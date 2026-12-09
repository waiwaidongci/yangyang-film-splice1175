"""HTTP-level smoke tests that do not require PostgreSQL or Redis."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from src.app import app
from src.domain import slow_lane


class WorkflowSmokeTests(unittest.TestCase):
    def test_workflow_exposes_slow_lane_policy(self):
        # No context manager: the lifespan opens database/redis pools which are
        # unavailable in this environment; the route itself has no dependencies.
        client = TestClient(app)
        response = client.get("/api/workflow")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        rule = payload["slow_lane_rule"]
        self.assertEqual(rule["review_quota"], slow_lane.REVIEW_QUOTA)
        self.assertEqual(rule["slow_lane_cap_ratio"], 2.0)
        self.assertTrue(rule["missed_slow_lane_must_stay_listed"])
        self.assertTrue(rule["never_silent_standard_release"])

    def test_release_routes_are_registered(self):
        paths = {route.path for route in app.routes}
        self.assertIn("/api/runs/{run_id}/release", paths)
        self.assertIn("/api/runs/{run_id}/release.csv", paths)
        self.assertIn("/api/runs/{run_id}/triage", paths)


if __name__ == "__main__":
    unittest.main(verbosity=2)
