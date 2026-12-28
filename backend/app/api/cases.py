"""Versioned local intake and explicit evidence selection."""
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.auth import actor, case_scope, require_case, shared
from app.decision_graph.graph_engine import DecisionGraph
from app.evidence.doc_ingestion import (
    DocumentParser, Rejected, check_path, FILE_LIMIT, TOTAL_BYTES, TOTAL_TEXT,
    MAX_SOURCES, MAX_EXCERPTS,
)
from app.intake import Draft, Submission, Confirmation, SourceInfo, build_case, check_fields, confirm
from app.models.database import get_db
from app.models.db_models import CaseAccessDB, CaseDB, CaseVersionDB, AuditLogDB
from app.schemas.entities import DecisionCase
from app.services.provider_scope import describe, require_route

router = APIRouter(prefix="/api/cases", tags=["Cases"])


def read(row):
    if row.data_json and row.data_json != "{}":
        return DecisionCase.model_validate_json(row.data_json)
    return DecisionCase(case_id=row.case_id, title=row.title, problem=row.problem,
                        proposed_decision=row.proposed_decision, version=row.version)


def response(row):
    case = read(row)
    return {"case_id": row.case_id, "title": row.title, "problem": row.problem,
            "proposed_decision": row.proposed_decision, "state": row.state, "version": row.version,
            "data": case.model_dump(mode="json"), "graph": DecisionGraph.from_case(case).to_data()}


async def save(db, case, event, **details):
    creating = event == "CASE_CREATED"
    if not creating:
        case.version += 1
    snapshot = case.model_dump_json()
    fields = dict(title=case.title, problem=case.problem, proposed_decision=case.proposed_decision,
                  context=case.context, version=case.version, data_json=snapshot, state="DRAFT")
    if creating:
        user = actor()
        if shared() and user.role != "ANALYST":
            raise HTTPException(403, "Only analysts may create cases.")
        db.add(CaseDB(case_id=case.case_id, organization_id=user.organization_id, created_by=user.user_id, **fields))
        if shared():
            await db.flush()
            db.add(CaseAccessDB(case_id=case.case_id, organization_id=user.organization_id, owner_id=user.user_id))
    else:
        changed = await db.execute(update(CaseDB).where(
            CaseDB.case_id == case.case_id, CaseDB.version == case.version - 1,
            CaseDB.state != "ANALYZING",
        ).values(**fields))
        if not changed.rowcount:
            raise HTTPException(409, "Case changed or a trial is active. Refresh the draft.")
        if shared():
            await db.execute(update(CaseAccessDB).where(CaseAccessDB.case_id == case.case_id)
                             .values(reviewer_id=None, run_id=None))
    if shared():
        for key in ("filename", "title", "exclusions", "scope"):
            details.pop(key, None)
    db.add(CaseVersionDB(case_id=case.case_id, version=case.version,
                         snapshot_json=snapshot, change_summary=event))
    db.add(AuditLogDB(case_id=case.case_id, event_type=event, actor=actor().user_id,
                      details=json.dumps({"version": case.version, **details})))
    await db.commit()


@router.post("/preview/target")
def preview_target(draft: Draft):
    """Compute suggestions only. No evidence, persistence or model access."""
    from app.decision_graph.review import equivalent_limit, target_limits
    try:
        check_fields(draft)
    except Rejected as exc:
        raise HTTPException(422, str(exc)) from exc
    goal = draft.target_metric or ""
    options = target_limits(goal, draft.units)
    numeric = {key for key in options if isinstance(key, tuple)}
    if not numeric:
        raise HTTPException(422, "Use one supported limit with a comparator and units.")
    return dict(limit=goal if equivalent_limit(goal) in numeric else f"{goal} {draft.units}",
                claim=any(equivalent_limit(c) in numeric for c in draft.claims),
                hard=any(equivalent_limit(c) in numeric for c in draft.hard_requirements + draft.constraints))


@router.post("", status_code=201)
async def create_case(req: Submission, db: AsyncSession = Depends(get_db)):
    try:
        case = build_case(req)
    except Rejected as exc:
        raise HTTPException(422, str(exc)) from exc
    await save(db, case, "CASE_CREATED", title=case.title)
    return response(await require_case(db, case.case_id))


@router.get("")
async def list_cases(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                     summary: bool = False, db: AsyncSession = Depends(get_db)):
    query = case_scope().order_by(CaseDB.updated_at.desc(), CaseDB.case_id)
    if not summary:
        # Preserve the original detailed response for existing clients.
        if shared():
            query = query.limit(limit).offset(offset)
        return [response(row) for row in await db.scalars(query)]
    columns = (CaseDB.case_id, CaseDB.title, CaseDB.problem, CaseDB.proposed_decision, CaseDB.state,
               CaseDB.version, CaseDB.updated_at)
    page = await db.execute(query.with_only_columns(*columns).limit(limit).offset(offset))
    totals = await db.execute(case_scope().with_only_columns(
        CaseDB.state, func.count(CaseDB.case_id)).group_by(CaseDB.state))
    counts = dict(totals.all())
    items = [dict(row) for row in page.mappings()]
    for item in items:
        if item["state"] not in ("CLOSED", "HUMAN_REVIEW"):
            continue
        last = await db.scalar(select(AuditLogDB.details).where(
            AuditLogDB.case_id == item["case_id"], AuditLogDB.event_type.like("HUMAN_REVIEW_%")
        ).order_by(AuditLogDB.id.desc()).limit(1))
        if last:
            details = json.loads(last)
            if details.get("version") == item["version"] and details.get("meaning"):
                item["meaning"] = details["meaning"]
                if details.get("recommendation"):
                    item["recommendation"] = details["recommendation"]
    return {"items": items, "counts": counts, "total": sum(counts.values())}


@router.get("/{case_id}")
async def get_case(case_id: str, db: AsyncSession = Depends(get_db)):
    return response(await require_case(db, case_id))


@router.get("/{case_id}/versions/{version}")
async def get_version(case_id: str, version: int, db: AsyncSession = Depends(get_db)):
    await require_case(db, case_id)
    old = await db.scalar(select(CaseVersionDB).where(
        CaseVersionDB.case_id == case_id, CaseVersionDB.version == version))
    if old is None:
        raise HTTPException(404, "Version not found.")
    return json.loads(old.snapshot_json)


@router.post("/{case_id}/observations")
async def preview_observations(case_id: str, version: int, draft: Draft, included: list[str],
                               db: AsyncSession = Depends(get_db)):
    from app.evidence.observations import candidates, preview_rows
    case = read(await require_case(db, case_id))
    if case.version != version:
        raise HTTPException(409, "Draft changed. Refresh the review.")
    try:
        check_fields(draft)
        evidence = [e for e in case.evidence if e.evidence_id in included]
        return preview_rows(draft, evidence, candidates(draft, evidence, version))
    except Rejected as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{case_id}/confirm")
async def confirm_draft(case_id: str, req: Confirmation, db: AsyncSession = Depends(get_db)):
    row = await require_case(db, case_id)
    case = read(row)
    require_route(req.review_mode)
    scope = describe()
    if req.version != case.version or req.provider_scope != scope:
        raise HTTPException(409, "Draft or provider changed. Refresh before confirming.")
    # Legacy callers without an explicit local route still require live permission.
    local_only = req.review_mode == "verified" and "review_mode" in req.model_fields_set
    if scope["mode"] == "LIVE" and not local_only and not req.allow_live:
        raise HTTPException(409, "Explicit permission for live processing is required.")
    if req.review_mode == "challenge":
        from app.models import runs
        from app.orchestration.focused import bind_challenge
        latest, saved = await runs.current_result(db, row)
        if not latest or not req.challenge or latest.run_id != req.challenge.baseline:
            raise HTTPException(409, "Select the latest completed local review.")
        if (case.provider_scope != scope or case.review_mode not in {"verified", "challenge"}
                or (saved["verdict"].get("review") or {}).get("routing_version") != "focused-v1"):
            raise HTTPException(409, "Run a current local review before requesting advice.")
        try:
            bind_challenge(case, req, saved["verdict"]["review"])
        except Rejected as exc:
            raise HTTPException(422, str(exc)) from exc
        await save(db, case, "DRAFT_CONFIRMED", scope=scope, challenge=case.challenge.kind,
                   baseline=latest.run_id)
        return response(await require_case(db, case_id))
    if req.challenge:
        raise HTTPException(422, "A challenge requires a separate confirmation.")
    # Older unconfirmed drafts may predate the confirmed_once marker. Recover
    # obligations only from this case's last confirmed snapshot, without editing it.
    if not case.confirmed:
        previous = await db.scalar(select(CaseVersionDB.snapshot_json).where(
            CaseVersionDB.case_id == case_id, CaseVersionDB.change_summary == "DRAFT_CONFIRMED",
            CaseVersionDB.version < case.version).order_by(CaseVersionDB.version.desc()).limit(1))
        if previous:
            known = {a.assumption_id: a for a in case.assumptions}
            for old in DecisionCase.model_validate_json(previous).assumptions:
                if old.assumption_id in known:
                    known[old.assumption_id].confirmed_once = True
                elif old.criticality or old.dependent_claim_ids:
                    old.confirmed_once = True
                    case.assumptions.append(old)
    original_links = {(c.claim_id, eid) for c in case.claims for eid in c.source_evidence_ids}
    try:
        confirm(case, req, actor().user_id)
    except Rejected as exc:
        raise HTTPException(422, str(exc)) from exc
    rejected = await db.scalars(select(AuditLogDB.details).where(
        AuditLogDB.case_id == case_id, AuditLogDB.event_type == "SOURCE_EXCLUDED"))
    case.exclusions = sorted({json.loads(d)["reason"] for d in rejected})
    case.exclusions.extend(f"{e.evidence_id} withheld by reviewer" for e in case.evidence
                           if e.evidence_id not in case.included_evidence_ids)
    new_links = {(c.claim_id, eid) for c in case.claims for eid in c.source_evidence_ids}
    for target, eid in sorted(original_links ^ new_links):
        event = "LINK_ADDED" if (target, eid) in new_links else "LINK_REMOVED"
        db.add(AuditLogDB(case_id=case_id, actor=actor().user_id, event_type=event,
                          details=json.dumps(dict(version=case.version + 1, target_id=target, evidence_id=eid))))
    await save(db, case, "DRAFT_CONFIRMED", scope=scope, included=case.included_evidence_ids,
               exclusions=case.exclusions)
    return response(await require_case(db, case_id))


def extract_selection(case, raw, name, info):
    check_path(name)
    check_fields(info)
    path = info.path or name
    if info.path and path.split("/")[-1] != name.split("/")[-1]:
        raise Rejected("Relative path must end with the selected filename.")
    if len(raw) > FILE_LIMIT:
        raise Rejected("File exceeds 2 MiB.")
    existing = case.evidence
    used = sum(e.metadata.get("source_bytes", 0) for e in existing)
    if used + len(raw) > TOTAL_BYTES:
        raise Rejected("Case exceeds 8 MiB of source files.")
    if len({e.metadata.get("source_id", e.evidence_id) for e in existing}) >= MAX_SOURCES:
        raise Rejected("Case exceeds 24 sources.")
    chunks = DocumentParser.parse_file(raw, path)
    if (sum(len(e.content) for e in [*existing, *chunks]) > TOTAL_TEXT
            or len(existing) + len(chunks) > MAX_EXCERPTS):
        raise Rejected("Case exceeds 120,000 extracted characters or 128 excerpts.")
    for chunk in chunks:
        chunk.metadata.update(info.model_dump(exclude_none=True, exclude={"path"}))
        if info.origin == "measurement":
            fields = ["workload", "environment", "time_window", "units", "methodology", "observed_at"]
            if "latency" in chunk.content.lower() and "p95" in chunk.content.lower():
                fields.append("percentile")
            missing = [key for key in fields if not getattr(info, key)]
            if missing:
                chunk.metadata["limitations"].append("Unknown measurement fields: " + ", ".join(missing))
    return [chunk.to_evidence() for chunk in chunks]


@router.post("/{case_id}/upload")
async def upload_document(
    case_id: str, file: UploadFile = File(...), metadata: str = Form("{}"),
    preview: bool = False, version: int | None = None, snapshot: str | None = None,
    replace_id: str | None = None, db: AsyncSession = Depends(get_db),
):
    row = await require_case(db, case_id)
    if row.state == "ANALYZING" or (version is not None and row.version != version):
        raise HTTPException(409, "Case changed or a trial is active. Refresh before uploading.")
    case = read(row)
    if replace_id:
        if version is None or (not preview and not snapshot):
            raise HTTPException(422, "Preview the replacement against a specific draft version.")
        if not any(e.evidence_id == replace_id for e in case.evidence):
            raise HTTPException(409, "Select an existing excerpt.")
        case.evidence = [e for e in case.evidence if e.evidence_id != replace_id]
    try:
        info = SourceInfo.model_validate_json(metadata)
        raw = await file.read(FILE_LIMIT + 1)
        items = await run_in_threadpool(extract_selection, case, raw, file.filename or "", info)
    except (Rejected, ValidationError) as exc:
        reason = str(exc) if isinstance(exc, Rejected) else "Invalid source metadata."
        db.add(AuditLogDB(case_id=case_id, event_type="SOURCE_EXCLUDED", actor=actor().user_id,
                          details=json.dumps({"version": case.version, "reason": reason})))
        await db.commit()
        raise HTTPException(422, reason) from exc
    if replace_id and len(items) != 1:
        raise HTTPException(422, "Replace one excerpt at a time or upload a separate source.")
    digest = items[0].metadata["snapshot"]
    if preview:
        return {"version": case.version, "snapshot": digest, "excerpts": items,
                "evidence_items_added": 0}
    if snapshot and snapshot != digest:
        raise HTTPException(409, "The source changed after preview.")
    if case.confirmed:
        for dependency in case.assumptions:
            dependency.confirmed_once = True
    case.exclusions = []
    if replace_id:
        items[0].metadata["replaces"] = replace_id
        for claim in case.claims:
            claim.source_evidence_ids = [items[0].evidence_id if eid == replace_id else eid
                                         for eid in claim.source_evidence_ids]
    case.evidence.extend(items)
    case.intake_version = 2
    case.confirmed = False
    case.challenge = None
    case.review_mode = "verified"
    case.provider_scope = {}
    case.included_evidence_ids = []
    await save(db, case, "EXCERPT_REPLACED" if replace_id else "DOCUMENT_INGESTED",
               evidence_id=replace_id, filename=file.filename, chunks_count=len(items),
               source_id=items[0].metadata["source_id"], snapshot=digest)
    return {"message": "Source added to draft. Confirm before trial.", "version": case.version,
            "chunks_extracted": len(items), "evidence_items_added": len(items), "added_ids": [e.evidence_id for e in items]}
