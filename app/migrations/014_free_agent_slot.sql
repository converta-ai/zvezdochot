-- 014 — девятый слот «Бесплатный_Агент» (Пакет 2 п.E).
--
-- В слот можно назначить только достоверно бесплатную модель: free-эндпоинт
-- OpenRouter (суффикс :free) или явную метку model_info.free в config.yaml.
-- Нулевой тариф признаком НЕ является — проверка в models.set_slot, живьём
-- по /model/info.
--
-- fallback_slot — запасной ПЛАТНЫЙ слот: бесплатные модели часто недоступны,
-- и при отказе вызов уходит на него — с видимым сообщением и ДВУМЯ записями
-- в журнале (неудачная попытка на бесплатной + фактический вызов на платной).
-- Молчаливого перескока нет. Настраивается там же, на экране слотов;
-- по умолчанию work1 (Рабочая_1).

alter table model_slots drop constraint model_slots_slot_check;
alter table model_slots add constraint model_slots_slot_check
    check (slot in ('top1', 'top2', 'work1', 'work2', 'coder',
                    'gen_image', 'gen_video', 'gen_audio', 'free_agent'));

alter table model_slots add column if not exists fallback_slot text;
alter table model_slots add constraint model_slots_fallback_check
    check (fallback_slot is null or
           fallback_slot in ('top1', 'top2', 'work1', 'work2', 'coder'));

insert into model_slots (slot, title, model, fallback_slot) values
    ('free_agent', 'Бесплатный_Агент', null, 'work1')
on conflict (slot) do nothing;

comment on column model_slots.fallback_slot is
    'только для free_agent: платный слот, на который уходит вызов при отказе бесплатной модели';
