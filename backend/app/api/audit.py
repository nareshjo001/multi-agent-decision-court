"""
Audit Trail REST Endpoints.
Implements Module 37 (Audit Trail).
"""

import json
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_case
from app.models.database import get_db
from app.models.db_models import AuditLogDB

# Exclude filenames, narratives, reviewer notes, provider messages and source text.
PUBLIC_FIELDS = {"reviewer_id", "scenario_id", "run_id", "version", "verdict_id", "verdict", "review_id", "source_id", "snapshot",
                 "chunks_count", "target_id", "status", "role", "attempt", "rounds", "prior_run_id",
                 "included", "evidence_id", "sequence", "relation"}


router = APIRouter(prefix="/api/audit", tags=["Audit"])


@router.get("/{case_id}")
async def get_case_audit_logs(case_id: str, db: AsyncSession = Depends(get_db),
                              limit: int | None = Query(None, ge=1, le=200),
                              before: int | None = Query(None, ge=1)):
    await require_case(db, case_id)
    query = select(AuditLogDB).where(AuditLogDB.case_id == case_id)
    if before is not None:
        query = query.where(AuditLogDB.id < before)
    logs = (await db.scalars(query.order_by(AuditLogDB.id.desc()).limit(limit))).all()
    logs.reverse()
    return [
        {
            "id": l.id,
            "case_id": l.case_id,
            "event_type": l.event_type,
            "actor": l.actor,
            "details": {k: v for k, v in json.loads(l.details or "{}").items() if k in PUBLIC_FIELDS},
            "timestamp": l.timestamp.isoformat(),
        }
        for l in logs
    ]
