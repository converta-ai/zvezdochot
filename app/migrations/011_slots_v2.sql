-- 011 — слоты моделей v2 (постановка владельца 28.08.2026, пункт 1).
--
-- Было: пять слотов, значение — алиас LiteLLM из хардкод-списка в models.py
-- («матрёшка ярлыков»). Стало: слот хранит КОНКРЕТНЫЙ model ID, как его знает
-- LiteLLM (значение выбирается живьём из /model/info, проверка — там же).
-- Слотов восемь: генераторные создаются уже сейчас с честным «не назначено»
-- (model IS NULL) — пайплайнов генерации пока нет, прятать слоты нельзя.
-- Значения существующих пяти слотов НЕ трогаем: подменять модель за админа
-- миграция не вправе, перевыбор — на экране «Мои агенты».
-- Журнал (слот + версия + фактическая модель) и версионирование — без изменений.

alter table model_slots drop constraint model_slots_slot_check;
alter table model_slots add constraint model_slots_slot_check
    check (slot in ('top1', 'top2', 'work1', 'work2', 'coder',
                    'gen_image', 'gen_video', 'gen_audio'));

alter table model_slots alter column model drop not null;

insert into model_slots (slot, title, model) values
    ('gen_image', 'Генератор_Картинок', null),
    ('gen_video', 'Генератор_Видео',    null),
    ('gen_audio', 'Генератор_Аудио',    null)
on conflict (slot) do nothing;
