update chats set agent = 'hermes', agent_session_id = null where agent = 'hermes-dimon';
update chats set participants = array_replace(participants, 'hermes-dimon', 'hermes')
 where 'hermes-dimon' = any(participants);
drop table if exists archie_models;
drop table if exists canon_sync;
drop index if exists projects_canon_key_idx;
drop index if exists projects_name_live_idx;
-- Записи из канона убираются вместе с их колонками; ветки, перепривязанные
-- на них, теряют project_id (on delete set null) — это цена отката.
delete from projects where source = 'canon';
alter table projects drop constraint if exists projects_source_check;
alter table projects
    drop column if exists source, drop column if exists canon_key, drop column if exists folder,
    drop column if exists domain, drop column if exists owner, drop column if exists lead_agent,
    drop column if exists goal_link, drop column if exists status_text, drop column if exists readiness,
    drop column if exists next_gate, drop column if exists canon_updated, drop column if exists files_count,
    drop column if exists superseded_at, drop column if exists synced_at;
alter table projects add constraint projects_name_key unique (name);
comment on table model_slots is null;
