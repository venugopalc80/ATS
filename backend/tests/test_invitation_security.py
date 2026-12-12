"""Security-focused tests for organisation invitation handling and release guards."""
import hashlib
import re
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
from pathlib import Path

from fastapi import HTTPException

from app import main
from app.routers import me


ORG = UUID("11111111-1111-4111-8111-111111111111")
USER = UUID("22222222-2222-4222-8222-222222222222")
INVITATION = UUID("33333333-3333-4333-8333-333333333333")
TOKEN = "a-secure-test-invitation-token-with-enough-length"


class InvitationCursor:
    def __init__(self, *, valid=True, membership=True):
        self.valid = valid
        self.membership = membership
        self.accepted = False
        self.sql = ""
        self.params = []
        self.rowcount = 0
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.sql = " ".join(sql.split()).lower()
        self.params = params or []
        self.queries.append((self.sql, self.params))
        if self.sql.startswith("update public.organization_invitations set accepted_at"):
            self.accepted = True
            self.rowcount = 1

    def fetchone(self):
        if "select id, organization_id, email, role" in self.sql:
            if not self.valid or self.accepted:
                return None
            invitation_id, token_hash, email = self.params
            if invitation_id != INVITATION or token_hash != hashlib.sha256(TOKEN.encode()).hexdigest() or email != "new.member@example.com":
                return None
            return {"id": INVITATION, "organization_id": ORG, "email": email, "role": "recruiter"}
        if "insert into public.organization_members" in self.sql:
            return {"user_id": USER} if self.membership else None
        if "select id, name, country_code, timezone from public.organizations" in self.sql:
            return {"id": ORG, "name": "AQERITH Test", "country_code": "GB", "timezone": "Europe/London"}
        raise AssertionError(f"Unexpected fetchone query: {self.sql}")


class InvitationConnection:
    def __init__(self, cursor):
        self.cursor_value = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_value


class InvitationAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cursor = InvitationCursor()

        @contextmanager
        def fake_connection():
            yield InvitationConnection(self.cursor)

        self.connection_patch = patch.object(me, "get_connection", fake_connection)
        self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)

    async def test_acceptance_binds_token_to_verified_email_and_creates_membership(self):
        result = await me.accept_organization_invitation(
            me.OrganizationInviteAccept(invitation_id=INVITATION, token=TOKEN),
            email="new.member@example.com",
            user_id=USER,
        )
        self.assertEqual(result["organization"]["id"], ORG)
        self.assertEqual(result["role"], "recruiter")
        lookup = next((sql, params) for sql, params in self.cursor.queries if "select id, organization_id, email, role" in sql)
        self.assertIn("lower(email) = %s", lookup[0])
        self.assertEqual(lookup[1][2], "new.member@example.com")
        self.assertTrue(self.cursor.accepted)

    async def test_wrong_email_or_invalid_token_is_rejected(self):
        with self.assertRaises(HTTPException) as caught:
            await me.accept_organization_invitation(
                me.OrganizationInviteAccept(invitation_id=INVITATION, token=TOKEN),
                email="different.person@example.com",
                user_id=USER,
            )
        self.assertEqual(caught.exception.status_code, 400)
        self.assertFalse(self.cursor.accepted)

    async def test_already_member_cannot_consume_invitation(self):
        self.cursor.membership = False
        with self.assertRaises(HTTPException) as caught:
            await me.accept_organization_invitation(
                me.OrganizationInviteAccept(invitation_id=INVITATION, token=TOKEN),
                email="new.member@example.com",
                user_id=USER,
            )
        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse(self.cursor.accepted)

    async def test_invitation_token_cannot_be_reused(self):
        payload = me.OrganizationInviteAccept(invitation_id=INVITATION, token=TOKEN)
        await me.accept_organization_invitation(payload, email="new.member@example.com", user_id=USER)
        with self.assertRaises(HTTPException) as caught:
            await me.accept_organization_invitation(payload, email="new.member@example.com", user_id=USER)
        self.assertEqual(caught.exception.status_code, 400)


class InvitationProviderFallbackTests(unittest.TestCase):
    @patch.dict("os.environ", {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "test-service-key"})
    @patch("app.routers.me.requests.post")
    def test_existing_auth_account_provider_rejection_uses_manual_link_fallback(self, post):
        post.return_value = SimpleNamespace(status_code=422)
        sent = me._supabase_admin_invite(
            "existing.user@example.com",
            "https://aqerith.com/accept-invitation?token=opaque",
            "AQERITH",
        )
        self.assertFalse(sent)
        self.assertEqual(post.call_count, 1)
        self.assertIn("/auth/v1/invite?", post.call_args.args[0])

    @patch("app.routers.me._auth_client")
    def test_acceptance_requires_a_confirmed_email(self, auth_client):
        auth_client.return_value.auth.get_user.return_value.user = SimpleNamespace(
            email="new.member@example.com",
            email_confirmed_at=None,
        )
        credentials = SimpleNamespace(credentials="valid-access-token")
        with self.assertRaises(HTTPException) as caught:
            me.get_verified_user_email(credentials)
        self.assertEqual(caught.exception.status_code, 403)


class ReleaseConfigurationTests(unittest.TestCase):
    def test_cors_preview_regex_matches_only_the_aqerith_vercel_project(self):
        cors = next(item for item in main.app.user_middleware if item.cls.__name__ == "CORSMiddleware")
        pattern = re.compile(cors.kwargs["allow_origin_regex"])
        self.assertIsNotNone(pattern.fullmatch(
            "https://aqerith-frontend-preview-123-venugopalc80-9526s-projects.vercel.app"
        ))
        self.assertIsNone(pattern.fullmatch(
            "https://another-project-preview-123-venugopalc80-9526s-projects.vercel.app"
        ))
        self.assertIsNone(pattern.fullmatch(
            "https://aqerith-frontend-preview-123-venugopalc80-9526s-projects.vercel.app.evil.test"
        ))

    def test_communications_policy_is_created_after_its_table(self):
        root = Path(__file__).resolve().parents[2]
        rbac = (root / "supabase/migrations/20261102043721_resource_level_access_control_v2.sql").read_text().lower()
        engage = (root / "supabase/migrations/20261102153000_aqerith_engage_candidate_communications.sql").read_text().lower()
        self.assertNotIn("create policy candidate_communications_resource_read", rbac)
        self.assertLess(
            engage.index("create table if not exists public.candidate_communications"),
            engage.index("create policy candidate_communications_resource_read"),
        )
        self.assertIn("private.can_access_candidate(candidate_id, organization_id)", engage)

    def test_candidate_dedupe_migration_fails_before_unique_index_on_duplicates(self):
        root = Path(__file__).resolve().parents[2]
        migration = (root / "supabase/migrations/20261116220000_candidate_privacy_and_dedupe.sql").read_text().lower()
        self.assertLess(migration.index("candidate email deduplication preflight failed"), migration.index("create unique index"))
        self.assertIn("having count(*) > 1", migration)
        self.assertIn("source_type text not null default 'other'", migration)

    def test_job_reference_migration_preserves_existing_identifiers(self):
        root = Path(__file__).resolve().parents[2]
        migration = (root / "supabase/migrations/20261116203219_simplify_job_references_to_aq_sequence.sql").read_text().lower()
        self.assertIn("fill only missing references", migration)
        self.assertIn("where j.job_code is null or btrim(j.job_code) = ''", migration)
        self.assertNotIn("drop index if exists public.jobs_organization_job_code_unique", migration)
        self.assertIn("preserve every non-empty historical reference", migration)


if __name__ == "__main__":
    unittest.main()

class InvitationPermissionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_route_denies_before_database(self, operation):
        with patch.object(me, "assert_org_permission", side_effect=HTTPException(status_code=403, detail="forbidden")) as permission, patch.object(me, "get_connection") as database:
            with self.assertRaises(HTTPException) as caught:
                await operation()
        self.assertEqual(caught.exception.status_code, 403)
        permission.assert_called_once_with(USER, ORG, "team.invite")
        database.assert_not_called()

    async def test_listing_invitations_requires_team_invite_permission(self):
        await self._assert_route_denies_before_database(
            lambda: me.list_organization_invitations(ORG, USER)
        )

    async def test_creating_invitation_requires_team_invite_permission(self):
        await self._assert_route_denies_before_database(
            lambda: me.create_organization_invitation(
                ORG, me.OrganizationInviteCreate(email="new.member@example.com"), USER
            )
        )

    async def test_resending_invitation_requires_team_invite_permission(self):
        await self._assert_route_denies_before_database(
            lambda: me.resend_organization_invitation(ORG, INVITATION, USER)
        )

    async def test_revoking_invitation_requires_team_invite_permission(self):
        await self._assert_route_denies_before_database(
            lambda: me.revoke_organization_invitation(ORG, INVITATION, USER)
        )

    def test_invitation_role_validation_rejects_unrecognised_roles(self):
        with self.assertRaises(ValueError):
            me.OrganizationInviteCreate(email="new.member@example.com", role="super_admin")

    def test_rbac_policy_targets_are_created_by_the_repository_migration_history(self):
        """Fail CI if RBAC targets absent tables or tables created after RBAC runs."""
        root = Path(__file__).resolve().parents[2]
        migrations = root / "supabase/migrations"
        migration_files = sorted(migrations.glob("*.sql"))
        rbac_file = migrations / "20261102043721_resource_level_access_control_v2.sql"
        self.assertTrue(rbac_file.exists(), "RBAC v2 migration must exist")

        created_before_or_during_rbac = set()
        for migration_file in migration_files:
            if migration_file.name > rbac_file.name:
                continue
            sql = migration_file.read_text()
            created_before_or_during_rbac.update(
                match.group(1).lower()
                for match in re.finditer(
                    r"create\s+table\s+(?:if\s+not\s+exists\s+)?(?:(?:public|private)\.)?([a-z_][a-z0-9_]*)",
                    sql,
                    flags=re.IGNORECASE,
                )
            )

        rbac = rbac_file.read_text()
        targets = {
            match.group(1).lower()
            for match in re.finditer(
                r"(?:drop\s+policy\s+if\s+exists\s+[^\s]+\s+on|create\s+policy\s+[^\s]+\s+on|alter\s+table|revoke\s+all\s+privileges\s+on\s+table)\s+public\.([a-z_][a-z0-9_]*)",
                rbac,
                flags=re.IGNORECASE,
            )
        }
        missing = sorted(targets - created_before_or_during_rbac)
        self.assertEqual(
            missing, [],
            f"RBAC migration targets tables not created by an earlier migration: {missing}",
        )

    def test_timestamped_migration_versions_are_unique(self):
        root = Path(__file__).resolve().parents[2]
        migrations = root / "supabase/migrations"
        versions = [
            path.name[:14]
            for path in migrations.glob("*.sql")
            if re.match(r"^\d{14}_", path.name)
        ]
        duplicates = sorted({version for version in versions if versions.count(version) > 1})
        self.assertEqual(duplicates, [], f"Duplicate Supabase migration versions: {duplicates}")

    def test_placements_schema_is_represented_before_workflow_audit_trigger(self):
        root = Path(__file__).resolve().parents[2]
        migrations = root / "supabase/migrations"
        placements = migrations / "20261004173641_007_placements.sql"
        audit = migrations / "20261005193908_workflow_audit_actor.sql"
        self.assertTrue(placements.exists(), "The placements table migration must be checked in")
        self.assertTrue(audit.exists(), "The workflow audit migration must be checked in")
        self.assertLess(placements.name, audit.name)
        self.assertIn("create table if not exists public.placements", placements.read_text().lower())

    def test_audit_event_resource_check_uses_application_then_organisation_arguments(self):
        root = Path(__file__).resolve().parents[2]
        migration = (root / "supabase/migrations/20261102043721_resource_level_access_control_v2.sql").read_text()
        self.assertIn(
            "private.can_access_application(entity_id, organization_id, auth.uid())",
            migration,
        )
        self.assertNotIn(
            "private.can_access_application(organization_id, entity_id, auth.uid())",
            migration,
        )

