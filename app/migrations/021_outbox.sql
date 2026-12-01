-- 021 — outbox: исходящая почта с example.com через Cloudflare Email Sending
-- (постановка владельца 06.09.2026, вторая половина почтового контура).
--
-- Правило, ради которого таблица и заведена: письмо клиенту уходит только по
-- пути draft → approved → sent, и одобряет владелец. Статусы держит check —
-- договорённость «агенты не пишут клиентам сами» становится схемой, а не
-- обещанием: строка без approved_at до sent не доходит (см. outbox.py).
--
-- Тело письма здесь, а не в библиотеке (в отличие от inbox): исходящее
-- редактируется до отправки и должно лежать целиком там, где меняется.
-- И html, и text обязательны — часть почтовых клиентов показывает только
-- текстовую версию, а её отсутствие само по себе поднимает спам-оценку.
--
-- cf_response — ответ Cloudflare целиком: {delivered, permanent_bounces, queued}.
-- messageId он не возвращает, поэтому «доставлено» читается только из него.

create table if not exists outbox (
    id           uuid primary key default gen_random_uuid(),
    to_address   text not null,
    from_address text not null,
    subject      text not null,
    body_html    text not null,
    body_text    text not null,
    status       text not null default 'draft'
                 check (status in ('draft', 'approved', 'sent', 'failed', 'canceled')),
    created_by   text not null,                 -- какой агент завёл черновик
    thread_id    uuid references inbox(id) on delete set null,       -- ответ на письмо
    work_item_id uuid references work_items(id) on delete set null,  -- под какую работу
    approved_at  timestamptz,
    sent_at      timestamptz,
    cf_response  jsonb,
    error        text,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

create index if not exists outbox_status_idx on outbox (status, created_at desc);
create index if not exists outbox_sent_idx   on outbox (sent_at desc) where status = 'sent';
create index if not exists outbox_thread_idx on outbox (thread_id) where thread_id is not null;

-- Доля отказов за 7 дней — тот же показатель, что Cloudflare рисует в панели.
-- Норма до 2%, тревога от 5%: выше домен начинает терять репутацию, и это
-- бьёт по всей почте с example.com, а не по одному письму.
--
-- Полезная часть ответа лежит в `result` (проверено живой отправкой 06.09.2026:
-- {"success":true,"result":{"queued":[…],"delivered":[],"permanent_bounces":[],
-- "suppressed_recipients":[],"message_id":"<…@example.com>"}}). Верхний
-- уровень читается вторым вариантом — на случай, если Cloudflare когда-нибудь
-- отдаст payload без обёртки: пустая вьюха врала бы «отказов нет».
create or replace view outbox_bounce_rate_7d as
with window7 as (
    select coalesce(cf_response -> 'result' -> 'permanent_bounces',
                    cf_response -> 'permanent_bounces') as bounces
      from outbox
     where status = 'sent' and sent_at >= now() - interval '7 days'
),
counted as (
    select count(*)::int as sent,
           count(*) filter (where jsonb_typeof(bounces) = 'array'
                              and jsonb_array_length(bounces) > 0)::int as bounced
      from window7
)
select sent,
       bounced,
       case when sent = 0 then null
            else round(100.0 * bounced / sent, 2) end as bounce_rate_pct,
       case when sent = 0                    then 'нет отправленных'
            when 100.0 * bounced / sent >= 5 then 'тревога'
            when 100.0 * bounced / sent >  2 then 'выше нормы'
            else                                  'норма'
       end as level
from counted;
