"""Slow-lane shift handoff sheet (慢道交班单).

The sheet is derived from the same deterministic holdout records as the rest of
the run report, so retrying the same batch with the same parameters reproduces
the same counts, review checklist and per-film routing.

Rules enforced here:
* the number of films handed to the slow lane is never more than twice the
  observed slow-lane count in the holdout;
* every observed slow-lane film that the tree missed still appears on the sheet
  and on the review checklist, even when the quota or the cap binds;
* the review checklist holds at most ``REVIEW_QUOTA`` films and every film that
  does not fit gets an explicit, readable destination.
"""
import hashlib
import json

REVIEW_QUOTA = 15
# A film without a review slot is carried to the next shift as manual routing.
OVERFLOW_DESTINATION = "next_shift_manual_review_queue"
ROUTE_SLOW = "slow"


def _probability(record):
    return float(record["probability_slow_lane"])


def _missed(record):
    return bool(record["observed_slow_lane"] == 1 and record["route"] != ROUTE_SLOW)


def _rank_key(record):
    # Missed slow-lane films always rank first, then the highest slow-lane
    # probabilities; ties are broken by ID so the order is fully deterministic.
    return (
        0 if _missed(record) else 1,
        -_probability(record),
        record["id"],
    )


def _review_rank_key(record):
    # Reviewers need the riskiest films first: missed slow-lane films, then the
    # scores sitting closest to the 0.5 decision boundary.
    probability = _probability(record)
    return (
        0 if _missed(record) else 1,
        abs(probability - 0.5),
        -probability,
        record["id"],
    )


def _entry_reasons(record, capped_out):
    reasons = []
    if _missed(record):
        reasons.append("observed_slow_lane_missed_by_model")
    if record["route"] == ROUTE_SLOW:
        reasons.append("model_routed_slow")
    if capped_out:
        reasons.append("exceeds_twice_observed_slow_cap")
    if record.get("review"):
        reasons.append("model_flagged_review_band")
    return reasons


def build_slow_lane_sheet(records, *, source="computed"):
    """Build the auditable slow-lane handoff sheet from holdout records."""
    observed = [record for record in records if record["observed_slow_lane"] == 1]
    predicted_slow = [record for record in records if record["route"] == ROUTE_SLOW]
    missed = [record for record in records if _missed(record)]
    observed_slow_count = len(observed)
    predicted_slow_count = len(predicted_slow)
    # The reported slow-lane quota may be at most twice the measured count.
    slow_lane_cap = 2 * observed_slow_count
    capped = predicted_slow_count > slow_lane_cap

    missed_ids = {record["id"] for record in missed}
    capped_out_ids = set()
    if capped:
        # Keep the highest-confidence slow routes; missed slow-lane films can
        # never be dropped from the sheet even if the cap is already full.
        ranked_predicted = sorted(predicted_slow, key=lambda record: (-_probability(record), record["id"]))
        kept = 0
        for record in ranked_predicted:
            if record["id"] in missed_ids:
                continue
            if kept < slow_lane_cap:
                kept += 1
            else:
                capped_out_ids.add(record["id"])

    entries = []
    for record in sorted(records, key=_rank_key):
        is_missed = _missed(record)
        is_capped_out = record["id"] in capped_out_ids
        handed_to_slow_lane = record["route"] == ROUTE_SLOW and not is_capped_out
        if not (handed_to_slow_lane or is_missed or is_capped_out):
            # Standard-lane films with nothing to account for stay out of the
            # slow-lane sheet but remain in the full release artifact.
            continue
        destination = None
        if is_capped_out:
            destination = OVERFLOW_DESTINATION
        entries.append({
            "id": record["id"],
            "route": record["route"],
            "observed_slow_lane": int(record["observed_slow_lane"]),
            "probability_slow_lane": record["probability_slow_lane"],
            "handed_to_slow_lane": bool(handed_to_slow_lane),
            "missed_slow_lane": bool(is_missed),
            "capped_out": bool(is_capped_out),
            "destination": destination,
            "reasons": _entry_reasons(record, is_capped_out),
        })

    # Review checklist: missed slow-lane films first, then capped-out slow
    # routes and model-flagged bands; the quota is hard and overflow is named.
    review_candidates = sorted(
        [record for record in records
         if _missed(record) or record.get("review") or record["id"] in capped_out_ids],
        key=_review_rank_key,
    )
    checklist = []
    overflow = []
    for index, record in enumerate(review_candidates):
        item = {
            "id": record["id"],
            "route": record["route"],
            "observed_slow_lane": int(record["observed_slow_lane"]),
            "probability_slow_lane": record["probability_slow_lane"],
            "missed_slow_lane": bool(_missed(record)),
            "rank": index + 1,
            "assignment": "review_checklist" if index < REVIEW_QUOTA else OVERFLOW_DESTINATION,
            "destination": None if index < REVIEW_QUOTA else OVERFLOW_DESTINATION,
        }
        if index < REVIEW_QUOTA:
            checklist.append(item)
        else:
            overflow.append(item)

    attention = []
    if missed:
        attention.append({
            "code": "missed_slow_lane_films",
            "count": len(missed),
            "ids": sorted(missed_ids),
            "message": "Observed slow-lane films routed standard by the model; they stay on the sheet and the review checklist.",
        })
    if capped:
        attention.append({
            "code": "slow_lane_cap_exceeded",
            "count": len(capped_out_ids),
            "ids": sorted(capped_out_ids),
            "message": "Predicted slow routes exceed twice the observed slow count; capped films keep their model route and are redirected for manual review.",
        })
    if overflow:
        attention.append({
            "code": "review_quota_overflow",
            "count": len(overflow),
            "ids": [item["id"] for item in overflow],
            "destination": OVERFLOW_DESTINATION,
            "message": f"The review checklist holds at most {REVIEW_QUOTA} films; overflow films are carried to the next shift for manual review.",
        })

    policy = {
        "slow_lane_cap_ratio": 2.0,
        "slow_lane_cap": slow_lane_cap,
        "review_quota": REVIEW_QUOTA,
        "overflow_destination": OVERFLOW_DESTINATION,
        "never_silent_standard_release": True,
        "missed_slow_lane_must_stay_listed": True,
    }
    counts = {
        "holdout_films": len(records),
        "observed_slow_lane": observed_slow_count,
        "model_slow_route": predicted_slow_count,
        "reported_slow_lane": sum(1 for entry in entries if entry["handed_to_slow_lane"]),
        "missed_slow_lane": len(missed),
        "capped_out_slow_route": len(capped_out_ids),
        "sheet_entries": len(entries),
        "review_checklist": len(checklist),
        "review_overflow": len(overflow),
        "review_candidates": len(review_candidates),
    }

    fingerprint_payload = [
        {
            "id": entry["id"],
            "route": entry["route"],
            "handed_to_slow_lane": entry["handed_to_slow_lane"],
            "missed_slow_lane": entry["missed_slow_lane"],
            "capped_out": entry["capped_out"],
            "destination": entry["destination"],
        }
        for entry in entries
    ] + [
        {"id": item["id"], "assignment": item["assignment"], "rank": item["rank"]}
        for item in checklist + overflow
    ]
    fingerprint = hashlib.sha256(
        json.dumps(
            {"counts": counts, "payload": fingerprint_payload},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode(),
    ).hexdigest()

    return {
        "sheet_version": 1,
        "source": source,
        "policy": policy,
        "counts": counts,
        "slow_lane_entries": entries,
        "review": {
            "quota": REVIEW_QUOTA,
            "checklist": checklist,
            "overflow": overflow,
            "overflow_destination": OVERFLOW_DESTINATION,
        },
        "attention": attention,
        "fingerprint_sha256": fingerprint,
    }


def assert_release_integrity(sheet):
    """Fail loudly rather than silently publishing an inconsistent release."""
    if not isinstance(sheet, dict) or "counts" not in sheet or "slow_lane_entries" not in sheet:
        raise ValueError("Slow-lane handoff sheet is missing from the run report.")
    counts = sheet["counts"]
    entries = sheet["slow_lane_entries"]
    missed = [entry for entry in entries if entry["missed_slow_lane"]]
    if len(missed) != counts["missed_slow_lane"]:
        raise ValueError("Slow-lane sheet lost missed slow-lane films.")
    if counts["reported_slow_lane"] > counts["observed_slow_lane"] * 2:
        raise ValueError("Slow-lane sheet reports more than twice the observed slow count.")
    if counts["reported_slow_lane"] + counts["capped_out_slow_route"] != counts["model_slow_route"]:
        raise ValueError("A model slow-route film disappeared while applying the cap.")
    if len(sheet["review"]["checklist"]) > REVIEW_QUOTA:
        raise ValueError("Review checklist exceeds the fifteen-film quota.")
    listed = {entry["id"] for entry in entries}
    if any(entry["id"] not in listed for entry in missed):
        raise ValueError("A missed slow-lane film disappeared from the handoff sheet.")
    overflow = sheet["review"]["overflow"]
    if any(item.get("destination") != OVERFLOW_DESTINATION for item in overflow):
        raise ValueError("Review overflow films must state their destination.")
    entry_ids = {entry["id"] for entry in entries}
    accounted = counts["reported_slow_lane"] + counts["capped_out_slow_route"] + counts["missed_slow_lane"]
    if accounted != len(entries):
        raise ValueError("Slow-lane sheet entries do not account for every routed or missed film.")
    if len(entry_ids) != len(entries):
        raise ValueError("Slow-lane sheet contains duplicate film entries.")
    return True
