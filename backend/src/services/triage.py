"""Return bounded, ordered review candidates from a completed computation."""
from src.domain import slow_lane
from src.enums import RunState
from src.errors import Problem
from src.services.runs import detail


def candidates(run_id, limit, offset):
    run = detail(run_id)
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "triage_not_ready", "Triage requires a successful run.")
    result = run["report"]
    # The review list is sourced from the same sheet as the release so that no
    # missed slow-lane film can disappear between triage and publication.
    stored = result.get("slow_lane_handoff")
    if stored is not None:
        sheet = stored
        slow_lane.assert_release_integrity(sheet)
    else:
        # Legacy report without a stored sheet: reconstruct deterministically.
        sheet = slow_lane.build_slow_lane_sheet(
            result["artifact"]["records"], source="reconstructed_from_artifact",
        )
    review = sheet["review"]
    assignments = {
        item["id"]: (item["assignment"], item["destination"], item["rank"])
        for item in review["checklist"] + review["overflow"]
    }
    records_by_id = {record["id"]: record for record in result["artifact"]["records"]}
    ordered_ids = [item["id"] for item in review["checklist"] + review["overflow"]]
    page_ids = ordered_ids[offset:offset + limit]
    items = []
    for record_id in page_ids:
        record = records_by_id[record_id]
        assignment, destination, rank = assignments[record_id]
        items.append({**record, "review_rank": rank, "review_assignment": assignment, "destination": destination})
    return {
        "run_id": run["id"],
        "next_action": result["handoff"]["action"],
        "total": len(ordered_ids),
        "offset": offset,
        "review_quota": review["quota"],
        "checklist_count": len(review["checklist"]),
        "overflow_count": len(review["overflow"]),
        "overflow_destination": review["overflow_destination"],
        "attention": sheet["attention"],
        "items": items,
    }
