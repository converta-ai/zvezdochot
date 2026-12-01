-- 007 — маршрут «agent»: ответ произведён контейнерным агентом (hermes, dsh,
-- opencode), модель — алиас LiteLLM, выбранный в ветке. Пункт A постановки
-- от 27.08.2026: отвечают все четыре собеседника, а не только Оркестратор.

alter table messages drop constraint if exists messages_route_check;
alter table messages add constraint messages_route_check
    check (route in ('claude-code', 'litellm', 'agent'));

alter table model_calls drop constraint if exists model_calls_route_check;
alter table model_calls add constraint model_calls_route_check
    check (route in ('claude-code', 'litellm', 'agent'));
