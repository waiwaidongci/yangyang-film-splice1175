import csv
import io

from src.database import pool
from src.domain.contract import RESOURCE
from src.domain import slow_lane
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, reviews, runs


def _handoff_sheet(report):
    """Return the sheet stored on the report, rebuilding it for legacy reports.

    Reports produced before the slow-lane feature have no sheet. Rebuilding one
    from the saved artifact keeps their records intact and makes the missing
    sheet explicit instead of silently publishing them as ordinary routes.
    """
    sheet = report.get("slow_lane_handoff")
    if sheet is None:
        sheet = slow_lane.build_slow_lane_sheet(report["artifact"]["records"], source="reconstructed_from_artifact")
    # Never publish an inconsistent sheet: a failure here blocks the release.
    slow_lane.assert_release_integrity(sheet)
    return sheet


def publication(run_id, actor_id=None):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        if review is None or review["verdict"] != Verdict.APPROVE:
            raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
        report = run["report"]
        try:
            sheet = _handoff_sheet(report)
        except ValueError as error:
            audit.record(
                conn, actor_id, "release.blocked", run_id,
                {"reason": str(error)[:300], "dataset_id": str(run["dataset_id"])},
            )
            raise Problem(409, "release_integrity_failed",
                          "The slow-lane handoff sheet failed integrity checks and cannot be published.") from None
        if sheet["attention"]:
            audit.record(
                conn, actor_id, "release.attention", run_id,
                {"items": [item["code"] for item in sheet["attention"]],
                 "source": sheet["source"]},
            )
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": report["dataset_sha256"],
        "handoff": report["handoff"],
        "slow_lane_handoff": sheet,
        "artifact": report["artifact"],
        "review": review,
    }


def _annotations(release):
    sheet = release["slow_lane_handoff"]
    entries = {entry["id"]: entry for entry in sheet["slow_lane_entries"]}
    review_ids = {item["id"] for item in sheet["review"]["checklist"]}
    overflow_ids = {item["id"] for item in sheet["review"]["overflow"]}
    annotated = {}
    for record_id, entry in entries.items():
        if record_id in review_ids:
            review_state = "review_checklist"
        elif record_id in overflow_ids:
            review_state = slow_lane.OVERFLOW_DESTINATION
        else:
            review_state = "not_required"
        if entry["capped_out"]:
            handoff_state = "slow_cap_exceeded"
        elif entry["handed_to_slow_lane"]:
            handoff_state = "slow_lane_handoff"
        elif entry["missed_slow_lane"]:
            handoff_state = "missed_slow_lane_listed"
        else:
            handoff_state = "standard_lane"
        annotated[record_id] = (handoff_state, review_state)
    return annotated


def render_csv(release):
    artifact = release["artifact"]
    annotations = _annotations(release)
    extra_columns = ["slow_lane_handoff_state", "review_assignment", "handoff_destination"]
    sheet = release["slow_lane_handoff"]
    destinations = {
        entry["id"]: entry["destination"]
        for entry in sheet["slow_lane_entries"] if entry["destination"]
    }
    destinations.update({
        item["id"]: item["destination"]
        for item in sheet["review"]["overflow"] if item["destination"]
    })
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"] + extra_columns)
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        state, review_state = annotations.get(row["id"], ("not_on_slow_lane_sheet", "not_required"))
        safe.update({
            "slow_lane_handoff_state": state,
            "review_assignment": review_state,
            "handoff_destination": destinations.get(row["id"], ""),
        })
        writer.writerow(safe)
    return buffer.getvalue()
