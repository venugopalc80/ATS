from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from app.db import get_connection

REVIEW_FIELDS = (
    "first_name", "last_name", "email", "phone", "city", "region",
    "country_code", "current_title", "years_experience", "skills",
)
VALID_STATUSES = {"active", "inactive", "placed", "do_not_contact"}


class RecoveryValidationError(ValueError):
    pass


class CandidateRecoveryService:
    def _check_snapshot(self, row: dict[str, Any]) -> dict[str, Any]:
        snapshot = row["snapshot"]
        blockers: list[str] = []
        flags: list[str] = []
        present = sum(
            1 for field in REVIEW_FIELDS
            if snapshot.get(field) not in (None, "", [])
        )
        if row["recovery_status"] != "approved_for_recovery":
            blockers.append("approval_required")
        if not snapshot.get("first_name") or not str(snapshot["first_name"]).strip():
            blockers.append("missing_first_name")
        if snapshot.get("status") not in VALID_STATUSES:
            blockers.append("invalid_status")
        code = snapshot.get("country_code")
        if code and (not isinstance(code, str) or re.fullmatch(r"[A-Z]{2}", code) is None or code == "UN"):
            blockers.append("country_code_requires_review")
        if not snapshot.get("email"):
            flags.append("email_missing")
        if not snapshot.get("last_name"):
            flags.append("last_name_missing")
        if not snapshot.get("phone"):
            flags.append("phone_missing")
        if not snapshot.get("resume_path"):
            flags.append("cv_not_available_in_archive")
        if snapshot.get("consent_recorded_at") is None:
            flags.append("historical_consent_not_recorded")
        return {
            "candidate_id": row["candidate_id"],
            "archive_status": row["recovery_status"],
            "eligible": not blockers,
            "blockers": blockers,
            "flags": flags,
            "present_fields": present,
            "missing_fields": len(REVIEW_FIELDS) - present,
        }

    def _contact_duplicates(
        self, cursor: Any, organization_id: UUID, candidate_id: UUID,
        email: str | None, phone: str | None
    ) -> tuple[bool, bool]:
        email_duplicate = False
        phone_duplicate = False
        if email and email.strip():
            cursor.execute(
                """
                select exists (
                    select 1 from private.recovered_candidate_snapshots
                    where organization_id=%s and candidate_id<>%s
                      and lower(trim(coalesce(snapshot->>'email',''))) = lower(trim(%s))
                ) or exists (
                    select 1 from public.candidates
                    where organization_id=%s and id<>%s
                      and lower(trim(coalesce(email,''))) = lower(trim(%s))
                ) as duplicate
                """,
                [organization_id, candidate_id, email, organization_id, candidate_id, email],
            )
            email_duplicate = bool(cursor.fetchone()["duplicate"])
        if phone and phone.strip():
            cursor.execute(
                """
                select exists (
                    select 1 from private.recovered_candidate_snapshots
                    where organization_id=%s and candidate_id<>%s
                      and regexp_replace(coalesce(snapshot->>'phone',''), '[^0-9]', '', 'g')
                          = regexp_replace(%s, '[^0-9]', '', 'g')
                ) or exists (
                    select 1 from public.candidates
                    where organization_id=%s and id<>%s
                      and regexp_replace(coalesce(phone,''), '[^0-9]', '', 'g')
                          = regexp_replace(%s, '[^0-9]', '', 'g')
                ) as duplicate
                """,
                [organization_id, candidate_id, phone, organization_id, candidate_id, phone],
            )
            phone_duplicate = bool(cursor.fetchone()["duplicate"])
        return email_duplicate, phone_duplicate

    def _latest_approval(
        self, cursor: Any, organization_id: UUID, candidate_id: UUID
    ) -> dict[str, Any] | None:
        cursor.execute(
            """
            select approval_status, duplicate_review_completed, retention_until
            from private.candidate_recovery_approvals
            where candidate_id=%s and organization_id=%s
            order by reviewed_at desc
            limit 1
            """,
            [candidate_id, organization_id],
        )
        return cursor.fetchone()

    async def summary(self, organization_id: UUID) -> dict[str, Any]:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select
                        count(*)::int as archived_count,
                        count(*) filter (where recovery_status='pending_review')::int as pending_review_count,
                        count(*) filter (where recovery_status='approved_for_recovery')::int as approved_count,
                        count(*) filter (where recovery_status='rejected')::int as rejected_count,
                        count(*) filter (where recovery_status='recovered')::int as recovered_count
                    from private.recovered_candidate_snapshots
                    where organization_id=%s
                    """,
                    [organization_id],
                )
                return cursor.fetchone()

    async def list_checks(
        self, organization_id: UUID, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select candidate_id, recovery_status, snapshot
                    from private.recovered_candidate_snapshots
                    where organization_id=%s
                    order by original_created_at, candidate_id
                    limit %s offset %s
                    """,
                    [organization_id, limit, offset],
                )
                results = []
                for row in cursor.fetchall():
                    result = self._check_snapshot(row)
                    email_duplicate, phone_duplicate = self._contact_duplicates(
                        cursor, organization_id, row["candidate_id"],
                        row["snapshot"].get("email"), row["snapshot"].get("phone")
                    )
                    if email_duplicate:
                        result["flags"].append("duplicate_email_requires_review")
                    if phone_duplicate:
                        result["flags"].append("shared_phone_requires_review")
                    results.append(result)
                return results

    async def candidate_check(
        self, organization_id: UUID, candidate_id: UUID
    ) -> dict[str, Any] | None:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select candidate_id, recovery_status, snapshot
                    from private.recovered_candidate_snapshots
                    where organization_id=%s and candidate_id=%s
                    """,
                    [organization_id, candidate_id],
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                result = self._check_snapshot(row)
                email_duplicate, phone_duplicate = self._contact_duplicates(
                    cursor, organization_id, candidate_id,
                    row["snapshot"].get("email"), row["snapshot"].get("phone")
                )
                if email_duplicate:
                    result["flags"].append("duplicate_email_requires_review")
                if phone_duplicate:
                    result["flags"].append("shared_phone_requires_review")
                return result

    async def record_approval(
        self,
        organization_id: UUID,
        candidate_id: UUID,
        reviewer_user_id: UUID,
        approval: dict[str, Any],
    ) -> UUID:
        retention_until = approval["retention_until"]
        if retention_until.tzinfo is None:
            raise RecoveryValidationError("retention_until_must_include_timezone")
        if retention_until <= datetime.now(timezone.utc):
            raise RecoveryValidationError("retention_until_must_be_in_the_future")
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select recovery_status
                    from private.recovered_candidate_snapshots
                    where organization_id=%s and candidate_id=%s
                    for update
                    """,
                    [organization_id, candidate_id],
                )
                archive = cursor.fetchone()
                if archive is None:
                    raise RecoveryValidationError("archive_record_not_found")
                if archive["recovery_status"] == "recovered":
                    raise RecoveryValidationError("candidate_already_recovered")
                cursor.execute(
                    """
                    insert into private.candidate_recovery_approvals (
                        candidate_id, organization_id, reviewer_user_id,
                        approval_status, lawful_basis, processing_purpose,
                        privacy_notice_version, retention_rule, retention_until,
                        duplicate_review_completed, decision_reference
                    ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    returning id
                    """,
                    [
                        candidate_id, organization_id, reviewer_user_id,
                        approval["approval_status"], approval["lawful_basis"],
                        approval["processing_purpose"], approval["privacy_notice_version"],
                        approval["retention_rule"], approval["retention_until"],
                        approval.get("duplicate_review_completed", False),
                        approval.get("decision_reference"),
                    ],
                )
                approval_id = cursor.fetchone()["id"]
                new_status = (
                    "approved_for_recovery"
                    if approval["approval_status"] == "approved"
                    else "rejected"
                )
                cursor.execute(
                    """
                    update private.recovered_candidate_snapshots
                    set recovery_status=%s
                    where organization_id=%s and candidate_id=%s
                    """,
                    [new_status, organization_id, candidate_id],
                )
                return approval_id

    async def create_batch(
        self, organization_id: UUID, initiated_by: UUID, candidate_ids: list[UUID]
    ) -> dict[str, Any]:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select candidate_id, source_event_id, recovery_status, snapshot
                    from private.recovered_candidate_snapshots
                    where organization_id=%s and candidate_id = any(%s)
                    for update
                    """,
                    [organization_id, candidate_ids],
                )
                rows = cursor.fetchall()
                if len(rows) != len(candidate_ids):
                    raise RecoveryValidationError("one_or_more_archive_records_not_found")
                for row in rows:
                    check = self._check_snapshot(row)
                    if not check["eligible"]:
                        raise RecoveryValidationError(
                            "candidate_not_eligible:" + ",".join(check["blockers"])
                        )
                    approval = self._latest_approval(cursor, organization_id, row["candidate_id"])
                    if approval is None or approval["approval_status"] != "approved":
                        raise RecoveryValidationError("privacy_approval_evidence_missing")
                    email_duplicate, phone_duplicate = self._contact_duplicates(
                        cursor, organization_id, row["candidate_id"],
                        row["snapshot"].get("email"), row["snapshot"].get("phone")
                    )
                    if (email_duplicate or phone_duplicate) and not approval["duplicate_review_completed"]:
                        raise RecoveryValidationError("duplicate_contact_review_required")
                    cursor.execute(
                        "select 1 from public.candidates where id=%s",
                        [row["candidate_id"]],
                    )
                    if cursor.fetchone() is not None:
                        raise RecoveryValidationError("candidate_uuid_already_exists")
                cursor.execute(
                    """
                    insert into private.candidate_recovery_batches
                        (organization_id, initiated_by, requested_count)
                    values (%s,%s,%s)
                    returning id, created_at
                    """,
                    [organization_id, initiated_by, len(rows)],
                )
                batch = cursor.fetchone()
                batch_id = batch["id"]
                for row in rows:
                    flags = self._check_snapshot(row)["flags"]
                    email_duplicate, phone_duplicate = self._contact_duplicates(
                        cursor, organization_id, row["candidate_id"],
                        row["snapshot"].get("email"), row["snapshot"].get("phone")
                    )
                    if email_duplicate or phone_duplicate:
                        flags.append("duplicate_contact_reviewed")
                    cursor.execute(
                        """
                        insert into private.candidate_recovery_items
                            (batch_id, candidate_id, source_event_id, validation_flags)
                        values (%s,%s,%s,%s)
                        """,
                        [batch_id, row["candidate_id"], row["source_event_id"], Jsonb(flags)],
                    )
                return {
                    "batch_id": batch_id,
                    "organization_id": organization_id,
                    "batch_status": "prepared",
                    "requested_count": len(rows),
                    "recovered_count": 0,
                    "failed_count": 0,
                    "created_at": batch["created_at"],
                    "completed_at": None,
                }

    async def execute_batch(
        self, organization_id: UUID, batch_id: UUID, actor_user_id: UUID
    ) -> dict[str, Any]:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select id, batch_status
                    from private.candidate_recovery_batches
                    where id=%s and organization_id=%s
                    for update
                    """,
                    [batch_id, organization_id],
                )
                batch = cursor.fetchone()
                if batch is None:
                    raise RecoveryValidationError("batch_not_found")
                if batch["batch_status"] in {"completed", "completed_with_errors"}:
                    cursor.execute(
                        """
                        select recovered_count, failed_count, batch_status
                        from private.candidate_recovery_batches
                        where id=%s
                        """,
                        [batch_id],
                    )
                    return {"batch_id": batch_id, **cursor.fetchone()}
                if batch["batch_status"] != "prepared":
                    raise RecoveryValidationError("batch_not_executable")
                cursor.execute(
                    "update private.candidate_recovery_batches set batch_status='executing' where id=%s",
                    [batch_id],
                )
                cursor.execute(
                    """
                    select candidate_id
                    from private.candidate_recovery_items
                    where batch_id=%s and item_status='queued'
                    order by candidate_id
                    """,
                    [batch_id],
                )
                candidate_ids = [row["candidate_id"] for row in cursor.fetchall()]

        for candidate_id in candidate_ids:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            select candidate_id, source_event_id, organization_id,
                                   original_created_at, recovery_status, snapshot
                            from private.recovered_candidate_snapshots
                            where candidate_id=%s and organization_id=%s
                            for update
                            """,
                            [candidate_id, organization_id],
                        )
                        archive = cursor.fetchone()
                        if archive is None or archive["recovery_status"] != "approved_for_recovery":
                            raise RecoveryValidationError("archive_approval_changed")
                        check = self._check_snapshot(archive)
                        if not check["eligible"]:
                            raise RecoveryValidationError("candidate_no_longer_eligible")
                        approval = self._latest_approval(cursor, organization_id, candidate_id)
                        if approval is None or approval["approval_status"] != "approved":
                            raise RecoveryValidationError("privacy_approval_missing")
                        email_duplicate, phone_duplicate = self._contact_duplicates(
                            cursor, organization_id, candidate_id,
                            archive["snapshot"].get("email"), archive["snapshot"].get("phone")
                        )
                        if (email_duplicate or phone_duplicate) and not approval["duplicate_review_completed"]:
                            raise RecoveryValidationError("duplicate_contact_review_required")
                        cursor.execute(
                            "select 1 from public.organizations where id=%s",
                            [organization_id],
                        )
                        if cursor.fetchone() is None:
                            raise RecoveryValidationError("organization_not_found")
                        cursor.execute(
                            "select 1 from public.candidates where id=%s",
                            [candidate_id],
                        )
                        if cursor.fetchone() is not None:
                            raise RecoveryValidationError("candidate_uuid_already_exists")
                        cursor.execute(
                            "select set_config('app.actor_user_id', %s, true)",
                            [str(actor_user_id)],
                        )
                        snapshot = archive["snapshot"]
                        values = {
                            "id": candidate_id,
                            "organization_id": organization_id,
                            "first_name": snapshot["first_name"].strip(),
                            "last_name": snapshot.get("last_name"),
                            "email": snapshot.get("email"),
                            "phone": snapshot.get("phone"),
                            "city": snapshot.get("city"),
                            "region": snapshot.get("region"),
                            "country_code": snapshot.get("country_code"),
                            "status": snapshot["status"],
                            "current_title": snapshot.get("current_title"),
                            "years_experience": snapshot.get("years_experience"),
                            "skills": snapshot.get("skills") or [],
                            "consent_recorded_at": snapshot.get("consent_recorded_at"),
                            "consent_purpose": snapshot.get("consent_purpose"),
                            "retention_until": approval["retention_until"],
                            "created_at": archive["original_created_at"],
                            "updated_at": snapshot.get("updated_at") or archive["original_created_at"],
                        }
                        columns = list(values)
                        placeholders = ", ".join(["%s"] * len(columns))
                        cursor.execute(
                            f"insert into public.candidates ({', '.join(columns)}) values ({placeholders})",
                            [values[column] for column in columns],
                        )
                        cursor.execute(
                            """
                            insert into private.candidate_recovery_items
                                (batch_id, candidate_id, source_event_id, item_status, processed_at)
                            values (%s,%s,%s,'recovered',now())
                            on conflict (batch_id,candidate_id)
                            do update set item_status='recovered', error_code=null, processed_at=now()
                            """,
                            [batch_id, candidate_id, archive["source_event_id"]],
                        )
                        cursor.execute(
                            """
                            update private.recovered_candidate_snapshots
                            set recovery_status='recovered'
                            where candidate_id=%s and organization_id=%s
                            """,
                            [candidate_id, organization_id],
                        )
            except RecoveryValidationError as exc:
                self._mark_item_failed(batch_id, candidate_id, str(exc))
            except Exception as exc:
                self._mark_item_failed(batch_id, candidate_id, type(exc).__name__)

        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    select
                        count(*) filter (where item_status='recovered')::int as recovered_count,
                        count(*) filter (where item_status='failed')::int as failed_count
                    from private.candidate_recovery_items
                    where batch_id=%s
                    """,
                    [batch_id],
                )
                counts = cursor.fetchone()
                final_status = "completed_with_errors" if counts["failed_count"] else "completed"
                cursor.execute(
                    """
                    update private.candidate_recovery_batches
                    set batch_status=%s, recovered_count=%s, failed_count=%s, completed_at=now()
                    where id=%s and organization_id=%s
                    """,
                    [final_status, counts["recovered_count"], counts["failed_count"], batch_id, organization_id],
                )
        return {
            "batch_id": batch_id,
            "batch_status": final_status,
            "recovered_count": counts["recovered_count"],
            "failed_count": counts["failed_count"],
        }

    def _mark_item_failed(self, batch_id: UUID, candidate_id: UUID, error_code: str) -> None:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    update private.candidate_recovery_items
                    set item_status='failed', error_code=%s, processed_at=now()
                    where batch_id=%s and candidate_id=%s
                    """,
                    [error_code[:120], batch_id, candidate_id],
                )


recovery_service = CandidateRecoveryService()
