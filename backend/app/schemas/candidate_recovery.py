from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class RecoveryApprovalIn(BaseModel):
    approval_status: Literal["approved", "rejected"]
    lawful_basis: str = Field(min_length=3, max_length=500)
    processing_purpose: str = Field(min_length=3, max_length=1000)
    privacy_notice_version: str = Field(min_length=1, max_length=120)
    retention_rule: str = Field(min_length=3, max_length=1000)
    retention_until: datetime
    duplicate_review_completed: bool = False
    decision_reference: str | None = Field(default=None, max_length=200)

    @field_validator("lawful_basis", "processing_purpose", "privacy_notice_version", "retention_rule")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("This field cannot be blank")
        return cleaned

    @field_validator("retention_until")
    @classmethod
    def retention_date_must_include_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Retention date must include a timezone")
        return value


class RecoveryBatchCreate(BaseModel):
    candidate_ids: list[UUID] = Field(min_length=1, max_length=100)

    @field_validator("candidate_ids")
    @classmethod
    def unique_candidate_ids(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Candidate IDs must be unique")
        return value


class RecoveryCandidateCheck(BaseModel):
    candidate_id: UUID
    archive_status: str
    eligible: bool
    blockers: list[str]
    flags: list[str]
    present_fields: int
    missing_fields: int


class RecoverySummary(BaseModel):
    organization_id: UUID
    archived_count: int
    pending_review_count: int
    approved_count: int
    rejected_count: int
    recovered_count: int


class RecoveryBatchOut(BaseModel):
    batch_id: UUID
    organization_id: UUID
    batch_status: str
    requested_count: int
    recovered_count: int
    failed_count: int
    created_at: datetime
    completed_at: datetime | None = None


class RecoveryExecutionOut(BaseModel):
    batch_id: UUID
    batch_status: str
    recovered_count: int
    failed_count: int
