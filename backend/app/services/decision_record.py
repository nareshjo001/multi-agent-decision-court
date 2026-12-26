"""Run-scoped decisions and exports for local or assigned review."""
import json
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import select, update

from app.api.auth import actor, require_case, shared
from app.models import runs
from app.models.db_models import AuditLogDB, CaseAccessDB, CaseDB, CourtRunDB, HumanReviewDB
from app.schemas.entities import generate_id


def utc(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


async def find_run(db, case_id, run_id):
    await require_case(db, case_id)
    run = await db.scalar(runs.runs(case_id).where(CourtRunDB.run_id == run_id))
    if not run:
        raise HTTPException(404, "Run not found.")
    return run


def approved_input(run):
    data = json.loads(run.input_json)
    if data.get("intake_version"):
        allowed = set(data.get("included_evidence_ids", []))
        # Keep the original version history intact when all sources were approved.
        if all(e["evidence_id"] in allowed for e in data.get("evidence", [])):
            return data
        data["evidence"] = [e for e in data.get("evidence", []) if e["evidence_id"] in allowed]
        if data.get("raw_text"):
            data["raw_text"] = None
        for claim in data.get("claims", []):
            claim["original_statement"] = None
    return data


def evidence_view(run):
    """Exact permitted lines from the selected immutable run. No raw uploads or private notes."""
    review = json.loads(run.snapshot_json)["verdict"].get("review") or {}
    if not review.get("route") or review.get("errors") or not review.get("checks"):
        return None
    checks = []
    for row in review["checks"]:
        quotes = [dict(option=c["option"], line=c["location"]["quote_line"], quote=c["quote"],
                       evidence_id=c["evidence_id"], result=c["relation"],
                       conditions={k: c["location"].get(k) for k in
                                   ("workload", "environment", "observed_at", "time_window", "methodology")})
                  for c in row["citations"]]
        # The shared reviewer gets the selected lines, never the owner's file metadata.
        context = [{k: n[k] for k in ("evidence_id", "line", "quote", "snapshot", "option", "purpose", "reason")
                    if k in n} for n in row.get("context", [])]
        checks.append(dict(label=row["label"], status=row["status"], hard=row["hard"],
                           readings=quotes, context=context, gaps=row["gaps"]))
    return dict(rationale=review["reason"], checks=checks, unknowns=review["unknowns"], objection=review["objection"],
                selected=review.get("selected_option"), next_check=review["next_check"],
                comparison=[dict(option=x["option"], unmet=x["unmet"]) for x in review["options"]])


def assignment(case_id):
    return select(AuditLogDB).where(
        AuditLogDB.case_id == case_id, AuditLogDB.event_type.in_(("REVIEW_ASSIGNED", "REVIEW_REVOKED"))
    ).order_by(AuditLogDB.id.desc()).limit(1)


async def evidence_grant(db, run):
    entry = await db.scalar(assignment(run.case_id))
    details = json.loads(entry.details) if entry else {}
    if (entry and entry.event_type == "REVIEW_ASSIGNED" and details.get("share_evidence") is True
            and details.get("reviewer_id") == actor().user_id and details.get("run_id") == run.run_id):
        return entry.id
    return None


def decision(run, review):
    label = json.loads(run.snapshot_json)["verdict"]["verdict"]
    if review.action == "ACKNOWLEDGE":
        meaning = "Summary acknowledged. No technical approval."
    elif review.action != "ACCEPT":
        meaning = "Revision requested" if review.action == "MODIFY" else "Recommendation rejected"
    elif label == "INSUFFICIENT_EVIDENCE":
        meaning = "Evidence gap acknowledged. No technical approval."
    elif label in ("JUSTIFIED", "VALID"):
        meaning = "Recommendation accepted"
    else:
        meaning = "Recommendation acknowledged. No unconditional approval."
    return dict(review_id=review.review_id, case_id=run.case_id, run_id=run.run_id, version=run.version,
                verdict_id=run.verdict_id, reviewer_id=review.reviewer_id, action=review.action,
                notes=review.notes, override_reason=review.override_reason, reviewed_at=utc(review.reviewed_at),
                meaning=meaning, simulated=not shared())


async def human_decision(db, run):
    # Existing records link the immutable review to the verdict via its atomic audit entry.
    entries = await db.scalars(select(AuditLogDB.details).where(
        AuditLogDB.case_id == run.case_id, AuditLogDB.event_type.like("HUMAN_REVIEW_%")
    ).order_by(AuditLogDB.id.desc()))
    for raw in entries:
        link = json.loads(raw)
        if (link.get("run_id"), link.get("version"), link.get("verdict_id")) == (
                run.run_id, run.version, run.verdict_id):
            row = await db.get(HumanReviewDB, link["review_id"])
            if row and row.case_id == run.case_id:
                return decision(run, row)
    return None


async def submit(db, case_id, req):
    case = await require_case(db, case_id, review=True)
    if case.state != "VERDICT_READY":
        raise HTTPException(409, "Only a current, unreviewed recommendation can be reviewed.")
    run, _ = await runs.current_result(db, case)
    if (not run or not (req.run_id or req.verdict_id)
            or (req.run_id is not None and req.run_id != run.run_id)
            or (req.verdict_id is not None and req.verdict_id != run.verdict_id)
            or (req.version is not None and req.version != case.version)):
        raise HTTPException(409, "Result changed or missing. Reload before reviewing.")
    if not req.action or not req.notes.strip():
        raise HTTPException(422, "Choose a decision and enter review notes.")
    reason = (req.override_reason or "").strip()
    if req.action.value not in ("ACCEPT", "ACKNOWLEDGE") and not reason:
        raise HTTPException(422, "Explain the modification or rejection.")
    # Check the latest run again in the write, including same-version reruns.
    current = runs.runs(case_id).with_only_columns(CourtRunDB.run_id).limit(1).scalar_subquery()
    grant = True
    if shared():
        grant = select(CaseAccessDB.case_id).where(
            CaseAccessDB.case_id == case_id, CaseAccessDB.organization_id == actor().organization_id,
            CaseAccessDB.owner_id == case.created_by, CaseAccessDB.reviewer_id == actor().user_id,
            CaseAccessDB.run_id == run.run_id).exists()
        if req.action.value == "ACCEPT":
            permission = await evidence_grant(db, run)
            if not permission or not evidence_view(run):
                raise HTTPException(403, "Deciding evidence unavailable. Acknowledge or request clarification.")
            # Recheck even when an owner narrows the grant to the same reviewer and run.
            current_permission = assignment(case_id).with_only_columns(AuditLogDB.id).scalar_subquery()
            grant = grant & (current_permission == permission)
    state = "CLOSED" if req.action.value in ("ACCEPT", "ACKNOWLEDGE") else "HUMAN_REVIEW"
    changed = await db.execute(update(CaseDB).where(
        CaseDB.case_id == case_id, CaseDB.version == run.version,
        CaseDB.state == "VERDICT_READY", current == run.run_id, grant
    ).values(state=state).execution_options(synchronize_session=False))
    if not changed.rowcount:
        raise HTTPException(409, "Recommendation already reviewed or replaced.")
    row = HumanReviewDB(review_id=generate_id("REV"), case_id=case_id, reviewer_id=actor().user_id,
                        action=req.action.value, notes=req.notes.strip(), override_reason=reason or None)
    saved = json.loads(run.snapshot_json).get("verdict") or {}
    assessment = saved.get("review") or {}
    db.add_all([row, runs.audit(run, "HUMAN_REVIEW_" + row.action,
                               recommendation=assessment.get("selected_option") or assessment.get("label")
                               or saved.get("verdict") or "Historical assessment",
                               meaning=decision(run, row)["meaning"],
                               review_id=row.review_id, verdict_id=run.verdict_id)])
    await db.commit()
    return {**decision(run, row), "new_state": state, "message": "Human decision recorded."}


def markdown(run, snapshot, human):
    content = (snapshot.get("report") or {}).get("markdown_content")
    if run.status != "COMPLETED" or not content:
        raise HTTPException(409, "No completed decision record for this trial.")
    scope = approved_input(run).get("provider_scope") or {}
    lines = [content, "## Review history", f"Case {run.case_id} · Version {run.version} · Run {run.run_id}",
             f"Reviewed by court on {utc(run.finished_at)} · {scope.get('mode', 'Legacy')} · "
             f"{scope.get('model', 'Model unrecorded')}",
             "Coverage is limited to the selected excerpts and supported checks. Source truth was not independently tested.",
             "## Human decision"]
    if human:
        lines.extend([f"{human['action']} · {human['meaning']}",
                      ("Simulated reviewer " if human["simulated"] else "Reviewer ") + f"{human['reviewer_id']} · {human['reviewed_at']}",
                      "Notes — " + human["notes"]])
        if human["override_reason"]:
            lines.append("Override reason — " + human["override_reason"])
    else:
        lines.append("No human decision recorded for this run.")
    return "\n\n".join(lines) + "\n"
