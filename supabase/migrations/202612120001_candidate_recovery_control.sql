-- Candidate recovery controls.
-- This migration does not restore candidates or change existing archive rows.
-- All recovery records remain in the private schema and are backend-only.

create table if not exists private.candidate_recovery_approvals (
    id uuid primary key default gen_random_uuid(),
    candidate_id uuid not null references private.recovered_candidate_snapshots(candidate_id) on delete restrict,
    organization_id uuid not null,
    reviewer_user_id uuid not null,
    approval_status text not null check (approval_status in ('approved', 'rejected')),
    lawful_basis text not null check (length(trim(lawful_basis)) between 3 and 500),
    processing_purpose text not null check (length(trim(processing_purpose)) between 3 and 1000),
    privacy_notice_version text not null check (length(trim(privacy_notice_version)) between 1 and 120),
    retention_rule text not null check (length(trim(retention_rule)) between 3 and 1000),
    retention_until timestamptz not null,
    duplicate_review_completed boolean not null default false,
    decision_reference text,
    reviewed_at timestamptz not null default now()
);

create index if not exists candidate_recovery_approvals_candidate_reviewed_idx
    on private.candidate_recovery_approvals (candidate_id, reviewed_at desc);
create index if not exists candidate_recovery_approvals_org_idx
    on private.candidate_recovery_approvals (organization_id, approval_status);

create table if not exists private.candidate_recovery_batches (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null,
    initiated_by uuid not null,
    batch_status text not null default 'prepared'
        check (batch_status in ('prepared', 'executing', 'completed', 'completed_with_errors', 'failed')),
    requested_count integer not null default 0 check (requested_count >= 0),
    recovered_count integer not null default 0 check (recovered_count >= 0),
    failed_count integer not null default 0 check (failed_count >= 0),
    created_at timestamptz not null default now(),
    completed_at timestamptz
);

create index if not exists candidate_recovery_batches_org_created_idx
    on private.candidate_recovery_batches (organization_id, created_at desc);

create table if not exists private.candidate_recovery_items (
    id uuid primary key default gen_random_uuid(),
    batch_id uuid not null references private.candidate_recovery_batches(id) on delete cascade,
    candidate_id uuid not null,
    source_event_id uuid not null,
    item_status text not null default 'queued'
        check (item_status in ('queued', 'recovered', 'skipped', 'failed')),
    error_code text,
    validation_flags jsonb not null default '[]'::jsonb,
    processed_at timestamptz,
    created_at timestamptz not null default now(),
    unique (batch_id, candidate_id)
);

create index if not exists candidate_recovery_items_batch_status_idx
    on private.candidate_recovery_items (batch_id, item_status);
create index if not exists candidate_recovery_items_candidate_idx
    on private.candidate_recovery_items (candidate_id);

alter table private.candidate_recovery_approvals enable row level security;
alter table private.candidate_recovery_batches enable row level security;
alter table private.candidate_recovery_items enable row level security;

revoke all on table private.candidate_recovery_approvals from public, anon, authenticated;
revoke all on table private.candidate_recovery_batches from public, anon, authenticated;
revoke all on table private.candidate_recovery_items from public, anon, authenticated;

grant select, insert, update on table private.candidate_recovery_approvals to service_role;
grant select, insert, update on table private.candidate_recovery_batches to service_role;
grant select, insert, update on table private.candidate_recovery_items to service_role;

-- Recovery changes only the archive workflow state; the original snapshot remains immutable.
grant update (recovery_status) on table private.recovered_candidate_snapshots to service_role;
