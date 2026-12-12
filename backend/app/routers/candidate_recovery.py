from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import assert_org_admin, get_current_user_id
from app.db import DatabaseConfigurationError, DatabaseConnectionError
from app.schemas.candidate_recovery import (
    RecoveryApprovalIn, RecoveryBatchCreate, RecoveryBatchOut,
    RecoveryCandidateCheck, RecoveryExecutionOut, RecoverySummary,
)
from app.services.candidate_recovery_service import (
    RecoveryValidationError, recovery_service,
)

router = APIRouter(prefix="/api/admin/recovery", tags=["candidate-recovery"])


def _database_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail="Recovery database operation failed")


def _authorize(user_id: UUID, organization_id: UUID) -> None:
    assert_org_admin(user_id, organization_id)


@router.get("/summary", response_model=RecoverySummary)
async def recovery_summary(
    organization_id: UUID,
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        return {"organization_id": organization_id, **(await recovery_service.summary(organization_id))}
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc


@router.get("/candidates", response_model=list[RecoveryCandidateCheck])
async def recovery_candidates(
    organization_id: UUID,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        return await recovery_service.list_checks(organization_id, limit, offset)
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc


@router.get("/candidates/{candidate_id}", response_model=RecoveryCandidateCheck)
async def recovery_candidate_check(
    candidate_id: UUID,
    organization_id: UUID,
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        result = await recovery_service.candidate_check(organization_id, candidate_id)
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Archived candidate not found")
    return result


@router.post("/candidates/{candidate_id}/approval", status_code=201)
async def record_recovery_approval(
    candidate_id: UUID,
    organization_id: UUID,
    payload: RecoveryApprovalIn,
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        approval_id = await recovery_service.record_approval(
            organization_id, candidate_id, user_id, payload.model_dump()
        )
        return {"approval_id": approval_id, "approval_status": payload.approval_status}
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc


@router.post("/batches", response_model=RecoveryBatchOut, status_code=201)
async def create_recovery_batch(
    organization_id: UUID,
    payload: RecoveryBatchCreate,
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        batch_id = await recovery_service.create_batch(
            organization_id, user_id, payload.candidate_ids
        )
        return {
            "batch_id": batch_id,
            "organization_id": organization_id,
            "batch_status": "prepared",
            "requested_count": len(payload.candidate_ids),
            "recovered_count": 0,
            "failed_count": 0,
            "created_at": None,
            "completed_at": None,
        }
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc


@router.post("/batches/{batch_id}/execute", response_model=RecoveryExecutionOut)
async def execute_recovery_batch(
    batch_id: UUID,
    organization_id: UUID,
    user_id: UUID = Depends(get_current_user_id),
):
    _authorize(user_id, organization_id)
    try:
        return await recovery_service.execute_batch(organization_id, batch_id, user_id)
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (DatabaseConfigurationError, DatabaseConnectionError) as exc:
        raise _database_error(exc) from exc
