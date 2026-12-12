-- Use short AQ-### references for new vacancies without rewriting existing
-- requisition identifiers that may already be present in emails, exports or APIs.
create table if not exists private.job_reference_sequences (
    organization_id uuid primary key references public.organizations(id) on delete cascade,
    last_value bigint not null default 0 check (last_value >= 0)
);

revoke all on table private.job_reference_sequences from public, anon, authenticated;

-- Fail closed before changing anything if historical identifiers already collide.
do $$
declare
  duplicate_groups bigint;
begin
  select count(*) into duplicate_groups
  from (
    select organization_id, job_code
    from public.jobs
    where job_code is not null and btrim(job_code) <> ''
    group by organization_id, job_code
    having count(*) > 1
  ) duplicates;
  if duplicate_groups > 0 then
    raise exception
      'Job reference preflight failed: % duplicate organisation/job-code groups exist. Reconcile them before retrying this migration.',
      duplicate_groups;
  end if;
end $$;

-- Fill only missing references. Preserve every non-empty historical reference.
with missing_ranked as (
    select
        j.id,
        j.organization_id,
        coalesce((
            select max(substring(existing.job_code from 4)::bigint)
            from public.jobs existing
            where existing.organization_id = j.organization_id
              and existing.job_code ~ '^AQ-[0-9]+$'
        ), 0) + row_number() over (
            partition by j.organization_id
            order by j.created_at, j.id
        ) as sequence_value
    from public.jobs j
    where j.job_code is null or btrim(j.job_code) = ''
)
update public.jobs j
set job_code = 'AQ-' || case
    when missing_ranked.sequence_value < 1000
      then lpad(missing_ranked.sequence_value::text, 3, '0')
    else missing_ranked.sequence_value::text
end
from missing_ranked
where j.id = missing_ranked.id
  and (j.job_code is null or btrim(j.job_code) = '');

-- Seed the counter from existing AQ-numeric references so the next value cannot
-- collide with an identifier already assigned to a vacancy.
insert into private.job_reference_sequences (organization_id, last_value)
select
    j.organization_id,
    coalesce(max(substring(j.job_code from 4)::bigint)
      filter (where j.job_code ~ '^AQ-[0-9]+$'), 0)
from public.jobs j
group by j.organization_id
on conflict (organization_id)
do update set last_value = greatest(
    private.job_reference_sequences.last_value,
    excluded.last_value
);

create unique index if not exists jobs_organization_job_code_unique
    on public.jobs (organization_id, job_code)
    where job_code is not null;

drop trigger if exists jobs_assign_job_reference on public.jobs;

create or replace function public.assign_job_reference()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
declare
    v_sequence bigint;
begin
    if tg_op = 'UPDATE' then
        -- Existing references are immutable, including references created before
        -- this format was introduced.
        new.job_code := old.job_code;
        return new;
    end if;

    insert into private.job_reference_sequences (organization_id, last_value)
    values (new.organization_id, 1)
    on conflict (organization_id)
    do update set last_value = private.job_reference_sequences.last_value + 1
    returning last_value into v_sequence;

    new.job_code := 'AQ-' || case
        when v_sequence < 1000 then lpad(v_sequence::text, 3, '0')
        else v_sequence::text
    end;
    return new;
end;
$$;

revoke all on function public.assign_job_reference() from public, anon, authenticated;

create trigger jobs_assign_job_reference
before insert or update of job_code on public.jobs
for each row
execute function public.assign_job_reference();

comment on column public.jobs.job_code is
    'Automatically generated immutable AQ-### reference for new requisitions; existing references are preserved.';
