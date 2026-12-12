import unittest
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.candidate_recovery import RecoveryApprovalIn, RecoveryBatchCreate
from app.services.candidate_recovery_service import CandidateRecoveryService


class CandidateRecoveryValidationTests(unittest.TestCase):
    def setUp(self):
        self.service = CandidateRecoveryService()
        self.row = {
            "candidate_id": uuid4(),
            "recovery_status": "approved_for_recovery",
            "snapshot": {
                "first_name": "Test",
                "last_name": "Candidate",
                "email": "candidate@example.test",
                "phone": None,
                "city": "London",
                "region": None,
                "country_code": "GB",
                "status": "active",
                "current_title": None,
                "years_experience": None,
                "skills": [],
                "resume_path": None,
                "consent_recorded_at": None,
            },
        }

    def test_valid_approved_record_is_eligible_and_missing_cv_is_flagged(self):
        result = self.service._check_snapshot(self.row)
        self.assertTrue(result["eligible"])
        self.assertIn("cv_not_available_in_archive", result["flags"])
        self.assertIn("historical_consent_not_recorded", result["flags"])

    def test_pending_archive_record_is_not_eligible(self):
        self.row["recovery_status"] = "pending_review"
        result = self.service._check_snapshot(self.row)
        self.assertFalse(result["eligible"])
        self.assertIn("approval_required", result["blockers"])

    def test_missing_first_name_is_blocked(self):
        self.row["snapshot"]["first_name"] = " "
        result = self.service._check_snapshot(self.row)
        self.assertFalse(result["eligible"])
        self.assertIn("missing_first_name", result["blockers"])

    def test_invalid_status_is_blocked(self):
        self.row["snapshot"]["status"] = "deleted"
        result = self.service._check_snapshot(self.row)
        self.assertFalse(result["eligible"])
        self.assertIn("invalid_status", result["blockers"])

    def test_united_nations_code_is_flagged_for_review(self):
        self.row["snapshot"]["country_code"] = "UN"
        result = self.service._check_snapshot(self.row)
        self.assertFalse(result["eligible"])
        self.assertIn("country_code_requires_review", result["blockers"])

    def test_lowercase_country_code_is_blocked_for_manual_review(self):
        self.row["snapshot"]["country_code"] = "gb"
        result = self.service._check_snapshot(self.row)
        self.assertFalse(result["eligible"])
        self.assertIn("country_code_requires_review", result["blockers"])

    def test_empty_skills_and_missing_optional_fields_are_not_fabricated(self):
        result = self.service._check_snapshot(self.row)
        self.assertEqual(result["missing_fields"], 4)
        self.assertEqual(self.row["snapshot"]["skills"], [])

    def test_approval_requires_explicit_retention_date(self):
        with self.assertRaises(ValidationError):
            RecoveryApprovalIn(
                approval_status="approved",
                lawful_basis="Legitimate interests",
                processing_purpose="Historical recruitment record review",
                privacy_notice_version="v1",
                retention_rule="Delete after the documented retention period",
            )

    def test_approval_requires_timezone_aware_retention_date(self):
        with self.assertRaises(ValidationError):
            RecoveryApprovalIn(
                approval_status="approved",
                lawful_basis="Legitimate interests",
                processing_purpose="Historical recruitment record review",
                privacy_notice_version="v1",
                retention_rule="Delete after the documented retention period",
                retention_until=datetime(2027, 1, 1),
            )

    def test_batch_rejects_duplicate_candidate_ids(self):
        candidate_id = uuid4()
        with self.assertRaises(ValidationError):
            RecoveryBatchCreate(candidate_ids=[candidate_id, candidate_id])


if __name__ == "__main__":
    unittest.main()
