-- 023 — версии черновиков исходящих (А1 конверта владельца 08.09.2026).
--
-- Правка черновика в редакторе сохраняет новую версию: кто, когда, что
-- изменилось (unified diff строк текста относительно предыдущей версии),
-- md5 тела. outbox.version — номер текущей версии, растёт при каждой правке.
-- Существующим письмам заводится версия 1 из их текущего содержимого.

alter table outbox add column if not exists version integer not null default 1;

create table if not exists outbox_versions (
    id         bigint generated always as identity primary key,
    outbox_id  uuid not null references outbox(id) on delete cascade,
    version    integer not null,
    to_address text not null,
    subject    text not null,
    body_text  text not null,
    body_html  text not null,
    body_md5   text not null,
    edited_by  text not null,
    diff       text,                       -- unified diff текста к предыдущей версии; у первой пусто
    created_at timestamptz not null default now(),
    unique (outbox_id, version)
);

insert into outbox_versions (outbox_id, version, to_address, subject, body_text, body_html,
                             body_md5, edited_by, created_at)
select id, 1, to_address, subject, body_text, body_html, md5(body_text), created_by, created_at
  from outbox
on conflict (outbox_id, version) do nothing;
