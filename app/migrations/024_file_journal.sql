-- 024 — журнал файловых операций Библиотеки (Б3 конверта владельца 08.09.2026).
--
-- Библиотека — двухпанельный файловый менеджер по белому списку корней
-- (files.py). Каждая операция — строка: кто, когда, что, откуда куда, вышло
-- или отказ (в т.ч. попытка выйти за корень через ../ или symlink).

create table if not exists file_journal (
    id         bigint generated always as identity primary key,
    at         timestamptz not null default now(),
    who        text not null,
    op         text not null,                 -- list, read, download, upload, write, mkdir, rename,
                                              -- copy, move, delete, restore, denied
    src_root   text,
    src_path   text,
    dst_root   text,
    dst_path   text,
    ok         boolean not null default true,
    detail     text,                          -- причина отказа / mime / примечание
    size_bytes bigint
);

create index if not exists file_journal_at_idx on file_journal (at desc);
