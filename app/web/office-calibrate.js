"use strict";
/* ============================================================
   Режим калибровки сцены «Офис». Конверт владельца 09.09, §3.

   Зачем он есть. Схема «Владелец описывает сдвиг словами → Арчи правит числа в карте →
   Владелец смотрит» не сходится: один круг стоит день, а прошлый круг дал регресс. Здесь
   Владелец расставляет всё сам: выделил, потащил, посмотрел, скопировал JSON.

   Файл грузится ТОЛЬКО по флагу `?calibrate=1` или сочетанию Ctrl+Shift+K в игровом
   режиме. Без флага его нет ни в разметке, ни в сети — боевая поверхность не тронута.

   Пока калибровка открыта, движок заморожен (`dev.freeze`): снимок продолжает обновлять
   экраны, доску и чипы, но людей не двигает — иначе поза и место уезжают из-под рук.
   ============================================================ */
(function () {
  const O = window.OFFICE, D = O && O.dev;
  if (!D) { console.warn('калибровка: движок сцены не готов'); return; }
  if (window.OFFICE_CALIB) return;
  window.OFFICE_CALIB = true;

  const LS = 'maxsquad.office.calib';       /* черновик: закрытая вкладка не стоит получаса */
  const map = O.state.map, man = O.state.man;
  const el = (t, c) => { const n = document.createElement(t); if (c) n.className = c; return n; };
  const pc = (v, total) => (v / total * 100) + '%';
  const round = v => Math.round(v * 10) / 10;

  const S = {
    items: [], byId: {}, sel: null, drag: null, grid: false,
    base: null, baseFig: null, baseGrowth: null, layer: null, panel: null, marks: {},
  };

  /* --------------------------------------------------- слой и панель */

  function scene() { return document.getElementById('oscene'); }

  function collect() {
    S.items = D.items();
    S.byId = {};
    for (const it of S.items) S.byId[it.id] = it;
  }

  function build() {
    const sc = scene();
    if (!sc) { console.warn('калибровка: сцены нет'); return; }
    D.freeze(true);
    S.base = JSON.parse(JSON.stringify({ desks: map.desks, rooms: map.rooms, objects: map.objects, zones: map.zones }));
    S.baseFig = man.scene_base_px;
    S.baseGrowth = {};
    for (const [id, a] of Object.entries(man.agents)) S.baseGrowth[id] = a.growth || 1;

    S.layer = el('div', 'ocal-layer');
    sc.appendChild(S.layer);
    S.panel = buildPanel();
    document.body.appendChild(S.panel);
    document.body.classList.add('ocal-open');
    collect();
    drawMarks();
    restore();
    bindKeys();
    select(S.sel || (S.items[0] && S.items[0].id));
  }

  /* --------------------------------------------------- метки на сцене */

  function drawMarks() {
    S.layer.innerHTML = '';
    S.marks = {};
    /* Порядок наложения — по площади: большая зона не должна забирать клик у якоря,
       который внутри неё лежит (первый же прогон проверки в это и уткнулся). */
    const area = it => it.kind === 'rect' ? (it.obj.w || 0) * (it.obj.h || 0) : 0;
    const full = map.width * map.height;
    for (const it of S.items) {
      const n = el('div', 'ocal-m ' + (it.kind === 'anchor' ? 'ocal-a' : 'ocal-r'));
      n.style.zIndex = it.kind === 'anchor' ? 1000 : Math.max(1, 900 - Math.round(area(it) / full * 900));
      n.dataset.id = it.id;
      n.title = it.label;
      S.layer.appendChild(n);
      S.marks[it.id] = n;
      n.addEventListener('pointerdown', e => startDrag(e, it.id));
    }
    const sp = el('div', 'ocal-sprite');       /* габариты спрайта выделенного персонажа */
    sp.id = 'ocalSprite';
    S.layer.appendChild(sp);
    place();
  }

  function place() {
    const W = map.width, H = map.height;
    for (const it of S.items) {
      const n = S.marks[it.id];
      if (!n) continue;
      if (it.kind === 'anchor') {
        n.style.left = pc(it.obj.x, W);
        n.style.top = pc(it.obj.y, H);
      } else {
        n.style.left = pc(it.obj.x, W);
        n.style.top = pc(it.obj.y, H);
        n.style.width = pc(it.obj.w, W);
        n.style.height = pc(it.obj.h, H);
      }
      n.classList.toggle('on', it.id === S.sel);
    }
    const sp = document.getElementById('ocalSprite');
    const it = S.byId[S.sel];
    const r = it && it.agent ? D.spriteRect(it.agent) : null;
    if (sp && r) {
      sp.style.display = 'block';
      sp.style.left = pc(r.x, W); sp.style.top = pc(r.y, H);
      sp.style.width = pc(r.w, W); sp.style.height = pc(r.h, H);
    } else if (sp) sp.style.display = 'none';
  }

  /* --------------------------------------------------- перетаскивание */

  function unit() {                     /* сколько пикселей исходника в одном пикселе экрана */
    const sc = scene();
    return map.width / (sc.getBoundingClientRect().width || 1);
  }

  function startDrag(e, id) {
    e.preventDefault();
    select(id);
    const it = S.byId[id];
    S.drag = { id, px: e.clientX, py: e.clientY, ox: it.obj.x, oy: it.obj.y, k: unit() };
    S.marks[id].setPointerCapture(e.pointerId);
    S.marks[id].addEventListener('pointermove', onDrag);
    S.marks[id].addEventListener('pointerup', endDrag);
    S.marks[id].addEventListener('pointercancel', endDrag);
  }

  function onDrag(e) {
    if (!S.drag) return;
    const it = S.byId[S.drag.id];
    it.obj.x = Math.round(S.drag.ox + (e.clientX - S.drag.px) * S.drag.k);
    it.obj.y = Math.round(S.drag.oy + (e.clientY - S.drag.py) * S.drag.k);
    applyLive(it);
  }

  function endDrag(e) {
    if (!S.drag) return;
    const n = S.marks[S.drag.id];
    n.removeEventListener('pointermove', onDrag);
    n.removeEventListener('pointerup', endDrag);
    n.removeEventListener('pointercancel', endDrag);
    S.drag = null;
    save();
  }

  /* Правка одного элемента: людей переставляем точечно, остальное — общей раскладкой. */
  function applyLive(it) {
    D.redraw();
    if (it.agent && (it.id.startsWith('seat:') || it.id.startsWith('stand:'))) D.replace(it.agent);
    place();
    fillNums();
  }

  /* --------------------------------------------------- панель */

  function buildPanel() {
    const p = el('aside', 'ocal');
    p.innerHTML = `
      <header>
        <b>Калибровка сцены</b>
        <button type="button" class="ocal-x" id="ocalHide" title="Свернуть">–</button>
      </header>
      <div class="ocal-body">
        <div class="ocal-row ocal-nums">
          <label>x<input type="number" id="ocalX" step="1"></label>
          <label>y<input type="number" id="ocalY" step="1"></label>
          <label>ш<input type="number" id="ocalW" step="1"></label>
          <label>в<input type="number" id="ocalH" step="1"></label>
        </div>
        <div class="ocal-sel" id="ocalSel">ничего не выделено</div>
        <div class="ocal-row" id="ocalPose">
          <button type="button" data-pose="stand">стоит</button>
          <button type="button" data-pose="sit">сидит</button>
          <button type="button" data-pose="walk">идёт</button>
        </div>
        <label class="ocal-sl">Общий рост фигур <output id="ocalFigV"></output>
          <input type="range" id="ocalFig" min="120" max="400" step="2"></label>
        <label class="ocal-sl" id="ocalGrowWrap">Рост выделенного <output id="ocalGrowV"></output>
          <input type="range" id="ocalGrow" min="50" max="200" step="1"></label>
        <label class="ocal-sl" id="ocalSizeWrap"><span id="ocalSizeName">Размер выделенного</span>
          <output id="ocalSizeV"></output>
          <input type="range" id="ocalSize" min="40" max="250" step="1"></label>
        <div class="ocal-note" id="ocalNote"></div>
        <label class="ocal-sl" id="ocalCropWrap">Глубина посадки <output id="ocalCropV"></output>
          <input type="range" id="ocalCrop" min="35" max="95" step="1"></label>
        <div class="ocal-row ocal-tools">
          <button type="button" id="ocalGrid">сетка</button>
          <button type="button" id="ocalReset">сбросить к карте</button>
        </div>
        <div class="ocal-row ocal-tools">
          <button type="button" id="ocalCopy">скопировать JSON</button>
          <button type="button" id="ocalDl">скачать файл</button>
        </div>
        <details class="ocal-load">
          <summary>загрузить JSON</summary>
          <textarea id="ocalIn" rows="4" placeholder="вставь патч и нажми «применить»"></textarea>
          <button type="button" id="ocalApply">применить</button>
        </details>
        <div class="ocal-msg" id="ocalMsg"></div>
        <div class="ocal-list" id="ocalList"></div>
      </div>`;
    setTimeout(() => wire(p), 0);
    return p;
  }

  function wire(p) {
    const $ = id => p.querySelector('#' + id);
    $('ocalHide').addEventListener('click', () => {
      p.classList.toggle('small');
      document.body.classList.toggle('ocal-open', !p.classList.contains('small'));
    });
    for (const k of ['X', 'Y', 'W', 'H']) {
      $('ocal' + k).addEventListener('change', () => {
        const it = S.byId[S.sel]; if (!it) return;
        const key = k.toLowerCase() === 'w' ? 'w' : k.toLowerCase() === 'h' ? 'h' : k.toLowerCase();
        if (it.kind === 'anchor' && (key === 'w' || key === 'h')) return;
        it.obj[key] = Math.round(+$('ocal' + k).value || 0);
        applyLive(it); save();
      });
    }
    p.querySelectorAll('#ocalPose button').forEach(b => b.addEventListener('click', () => {
      const it = S.byId[S.sel]; if (!it || !it.agent) return;
      D.pose(it.agent, b.dataset.pose);
      p.querySelectorAll('#ocalPose button').forEach(x => x.classList.toggle('on', x === b));
      place();
    }));
    $('ocalFig').addEventListener('input', () => {
      man.scene_base_px = D.figures(+$('ocalFig').value);
      $('ocalFigV').textContent = man.scene_base_px + ' px';
      place(); save();
    });
    $('ocalGrow').addEventListener('input', () => {
      const it = S.byId[S.sel]; if (!it || !it.agent) return;
      const g = D.growth(it.agent, +$('ocalGrow').value / 100);
      $('ocalGrowV').textContent = g.toFixed(2) + '×';
      place(); save();
    });
    $('ocalSize').addEventListener('input', () => {
      const it = S.byId[S.sel]; if (!it || it.kind !== 'rect') return;
      const k = +$('ocalSize').value / 100;
      const b = baseOf(it.id);
      if (!b) return;
      const cx = b.x + b.w / 2, cy = b.y + b.h / 2;
      it.obj.w = Math.max(4, Math.round(b.w * k));
      it.obj.h = Math.max(4, Math.round(b.h * k));
      it.obj.x = Math.round(cx - it.obj.w / 2);
      it.obj.y = Math.round(cy - it.obj.h / 2);
      $('ocalSizeV').textContent = Math.round(k * 100) + ' %';
      applyLive(it); save();
    });
    $('ocalCrop').addEventListener('input', () => {
      const it = S.byId[S.sel]; if (!it || !it.id.startsWith('seat:')) return;
      it.obj.crop = +$('ocalCrop').value / 100;
      $('ocalCropV').textContent = it.obj.crop.toFixed(2);
      if (it.agent) D.pose(it.agent, 'sit');
      place(); save();
    });
    $('ocalGrid').addEventListener('click', () => {
      S.grid = !S.grid;
      S.layer.classList.toggle('grid', S.grid);
      $('ocalGrid').classList.toggle('on', S.grid);
    });
    $('ocalReset').addEventListener('click', reset);
    $('ocalCopy').addEventListener('click', copy);
    $('ocalDl').addEventListener('click', download);
    $('ocalApply').addEventListener('click', () => loadPatch($('ocalIn').value));
    buildList(p);
  }

  function buildList(p) {
    const box = p.querySelector('#ocalList');
    box.innerHTML = '';
    const groups = {};
    for (const it of S.items) (groups[it.group] = groups[it.group] || []).push(it);
    for (const [name, list] of Object.entries(groups)) {
      const h = el('h5'); h.textContent = name + ' · ' + list.length; box.appendChild(h);
      for (const it of list) {
        const b = el('button', 'ocal-item');
        b.type = 'button';
        b.dataset.id = it.id;
        b.textContent = it.label;
        b.addEventListener('click', () => select(it.id));
        box.appendChild(b);
      }
    }
  }

  function select(id) {
    if (!S.byId[id]) return;
    S.sel = id;
    const it = S.byId[id];
    S.panel.querySelectorAll('.ocal-item').forEach(b => b.classList.toggle('on', b.dataset.id === id));
    const $ = x => S.panel.querySelector('#' + x);
    $('ocalSel').textContent = it.label + ' · ' + it.id;
    $('ocalPose').style.display = it.agent ? 'flex' : 'none';
    $('ocalGrowWrap').style.display = it.agent ? 'block' : 'none';
    $('ocalSizeWrap').style.display = it.kind === 'rect' ? 'block' : 'none';
    /* Предмет из фона ползунком не уменьшить — меняется только область клика.
       Говорим это прямо, а не молчим: ловушка приёмки 09.09. */
    const bg = it.kind === 'rect' && !it.painted;
    $('ocalSizeName').textContent = bg ? 'Область клика' : 'Размер выделенного';
    $('ocalNote').textContent = bg
      ? 'Предмет нарисован в фоне — ползунок меняет только область клика, не картинку.'
      : '';
    $('ocalNote').style.display = bg ? 'block' : 'none';
    $('ocalCropWrap').style.display = id.startsWith('seat:') ? 'block' : 'none';
    if (it.agent) {
      const g = (man.agents[it.agent] && man.agents[it.agent].growth) || 1;
      $('ocalGrow').value = Math.round(g * 100);
      $('ocalGrowV').textContent = g.toFixed(2) + '×';
    }
    if (it.kind === 'rect') {
      const b = baseOf(id);
      const k = b && b.w ? it.obj.w / b.w : 1;
      $('ocalSize').value = Math.round(k * 100);
      $('ocalSizeV').textContent = Math.round(k * 100) + ' %';
    }
    if (id.startsWith('seat:')) {
      const c = it.obj.crop || man.seat_crop;
      $('ocalCrop').value = Math.round(c * 100);
      $('ocalCropV').textContent = c.toFixed(2);
    }
    $('ocalFig').value = man.scene_base_px;
    $('ocalFigV').textContent = man.scene_base_px + ' px';
    /* Выделил кресло — персонаж туда садится, выделил место стоя — встаёт. Иначе якорь
       двигаешь вслепую: спрайт в это время может стоять в зоне отдыха. */
    if (it.agent && (id.startsWith('seat:') || id.startsWith('stand:'))) {
      const kind = id.startsWith('seat:') ? 'sit' : 'stand';
      D.pose(it.agent, kind);
      S.panel.querySelectorAll('#ocalPose button').forEach(b => b.classList.toggle('on', b.dataset.pose === kind));
    }
    fillNums();
    place();
    const row = S.panel.querySelector('.ocal-item.on');
    if (row) row.scrollIntoView({ block: 'nearest' });
  }

  function fillNums() {
    const it = S.byId[S.sel]; if (!it) return;
    const $ = x => S.panel.querySelector('#' + x);
    $('ocalX').value = Math.round(it.obj.x);
    $('ocalY').value = Math.round(it.obj.y);
    const rect = it.kind === 'rect';
    $('ocalW').disabled = !rect; $('ocalH').disabled = !rect;
    $('ocalW').value = rect ? Math.round(it.obj.w) : '';
    $('ocalH').value = rect ? Math.round(it.obj.h) : '';
  }

  function bindKeys() {
    document.addEventListener('keydown', e => {
      if (!S.sel || !S.panel) return;
      if (/^(INPUT|TEXTAREA)$/.test((e.target && e.target.tagName) || '')) return;
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (!d) return;
      e.preventDefault();
      const k = e.shiftKey ? 10 : 1;
      const it = S.byId[S.sel];
      it.obj.x += d[0] * k;
      it.obj.y += d[1] * k;
      applyLive(it); save();
    });
  }

  /* --------------------------------------------------- патч, черновик, откат */

  function baseOf(id) {
    /* тот же элемент в копии карты на момент входа */
    const b = S.base;
    const [kind, a, i] = id.split(':');
    const desk = k => (b.desks.find(d => d.id === k) || null);
    if (kind === 'seat') return (desk(a) || b.rooms[a] || {}).seat;
    if (kind === 'stand') return (desk(a) || b.rooms[a] || {}).stand;
    if (kind === 'hot') { const d = desk(a); return d ? d.rect : (b.rooms[a] || {}).desk; }
    if (kind === 'screen') { const d = desk(a); return d ? d.screen : (b.rooms[a] || {}).screen; }
    if (kind === 'screen2') return (b.rooms[a] || {}).screen2;
    if (kind === 'obj') { const o = b.objects.find(o => o.id === a); return o && o.rect; }
    if (kind === 'approach') { const o = b.objects.find(o => o.id === a); return o && o.approach; }
    if (kind === 'spot') { const o = b.objects.find(o => o.id === a); return o && o.spots && o.spots[+i]; }
    if (kind === 'zone') { const z = b.zones.find(z => z.id === a); return z && z.rect; }
    if (id === 'board') { const o = b.objects.find(o => o.id === 'kanban'); return o && o.stickers.rect; }
    if (id === 'lamp') { const o = b.objects.find(o => o.id === 'machine'); return o && o.lamp; }
    if (id === 'belt') { const o = b.objects.find(o => o.id === 'machine'); return o && o.belt; }
    return null;
  }

  function num(o, keys) {
    const out = {};
    for (const k of keys) if (o[k] != null) out[k] = Math.round(o[k] * 100) / 100;
    return out;
  }

  function changed(it) {
    const b = baseOf(it.id);
    if (!b) return false;
    const keys = it.kind === 'rect' ? ['x', 'y', 'w', 'h'] : ['x', 'y'];
    if (keys.some(k => Math.round(it.obj[k]) !== Math.round(b[k]))) return true;
    if (it.id.startsWith('seat:') && (it.obj.crop || 0) !== (b.crop || 0)) return true;
    return false;
  }

  function patch() {
    const out = { build: (document.querySelector('meta[name="office-build"]') || {}).content || '', };
    const put = (path, val) => {
      let cur = out;
      for (let i = 0; i < path.length - 1; i++) cur = cur[path[i]] = cur[path[i]] || {};
      cur[path[path.length - 1]] = val;
    };
    for (const it of S.items) {
      if (!changed(it)) continue;
      const keys = it.kind === 'rect' ? ['x', 'y', 'w', 'h'] : ['x', 'y'];
      const val = num(it.obj, keys.concat(it.id.startsWith('seat:') ? ['crop'] : []));
      const [kind, a, i] = it.id.split(':');
      const isDesk = map.desks.some(d => d.id === a);
      if (kind === 'seat' || kind === 'stand') put([isDesk ? 'desks' : 'rooms', a, kind], val);
      else if (kind === 'hot') put([isDesk ? 'desks' : 'rooms', a, isDesk ? 'rect' : 'desk'], val);
      else if (kind === 'screen' || kind === 'screen2') put([isDesk ? 'desks' : 'rooms', a, kind], val);
      else if (kind === 'obj') put(['objects', a, 'rect'], val);
      else if (kind === 'approach') put(['objects', a, 'approach'], val);
      else if (kind === 'spot') put(['objects', a, 'spots', i], val);
      else if (kind === 'zone') put(['zones', a, 'rect'], val);
      else if (it.id === 'board') put(['objects', 'kanban', 'stickers'], val);
      else if (it.id === 'lamp') put(['objects', 'machine', 'lamp'], val);
      else if (it.id === 'belt') put(['objects', 'machine', 'belt'], val);
    }
    if (man.scene_base_px !== S.baseFig) out.scene_base_px = man.scene_base_px;
    const gr = {};
    for (const [id, a] of Object.entries(man.agents)) {
      const g = a.growth || 1;
      if (Math.abs(g - (S.baseGrowth[id] || 1)) > 0.001) gr[id] = g;
    }
    if (Object.keys(gr).length) out.growth = gr;
    return out;
  }

  function msg(text, bad) {
    const n = S.panel.querySelector('#ocalMsg');
    n.textContent = text;
    n.classList.toggle('bad', !!bad);
    clearTimeout(msg.t);
    msg.t = setTimeout(() => { n.textContent = ''; n.classList.remove('bad'); }, 6000);
  }

  function text() { return JSON.stringify(patch(), null, 1); }

  function copy() {
    const t = text();
    const n = Object.keys(patch()).length - 1;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(t)
        .then(() => msg(`скопировано, изменённых разделов: ${n}`))
        .catch(() => fallbackCopy(t, n));
    } else fallbackCopy(t, n);
  }

  function fallbackCopy(t, n) {
    const ta = S.panel.querySelector('#ocalIn');
    ta.closest('details').open = true;
    ta.value = t;
    ta.select();
    msg('буфер недоступен — текст в поле ниже, скопируй вручную', true);
  }

  function download() {
    const blob = new Blob([text()], { type: 'application/json' });
    const a = el('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'office-calib.json';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    msg('файл office-calib.json сохранён');
  }

  function loadPatch(raw) {
    let p;
    try { p = JSON.parse(raw); } catch (e) { msg('не разобрал JSON: ' + e.message, true); return; }
    let n = 0;
    const set = (obj, val) => { if (!obj) return; for (const k of ['x', 'y', 'w', 'h', 'crop']) if (val[k] != null) obj[k] = val[k]; n++; };
    for (const [id, v] of Object.entries(p.desks || {})) {
      const d = map.desks.find(d => d.id === id); if (!d) continue;
      for (const [k, val] of Object.entries(v)) set(d[k], val);
    }
    for (const [id, v] of Object.entries(p.rooms || {})) {
      const r = map.rooms[id]; if (!r) continue;
      for (const [k, val] of Object.entries(v)) set(r[k], val);
    }
    for (const [id, v] of Object.entries(p.objects || {})) {
      const o = map.objects.find(o => o.id === id); if (!o) continue;
      for (const [k, val] of Object.entries(v)) {
        if (k === 'stickers') set(o.stickers.rect, val);
        else if (k === 'spots') for (const [i, sv] of Object.entries(val)) set(o.spots[+i], sv);
        else set(o[k], val);
      }
    }
    for (const [id, v] of Object.entries(p.zones || {})) {
      const z = map.zones.find(z => z.id === id); if (!z) continue;
      set(z.rect, v.rect || v);
    }
    if (p.scene_base_px) D.figures(p.scene_base_px);
    for (const [id, g] of Object.entries(p.growth || {})) D.growth(id, g);
    collect(); D.redraw();
    for (const it of S.items) if (it.agent) D.replace(it.agent);
    place(); fillNums(); save();
    msg(`применил, элементов: ${n}`);
  }

  function reset() {
    const b = S.base;
    for (const d of map.desks) {
      const o = b.desks.find(x => x.id === d.id);
      if (o) { Object.assign(d.seat, o.seat); Object.assign(d.stand, o.stand); Object.assign(d.rect, o.rect); Object.assign(d.screen, o.screen); }
    }
    for (const [k, r] of Object.entries(map.rooms)) {
      const o = b.rooms[k];
      if (!o) continue;
      ['seat', 'stand', 'desk', 'screen', 'screen2'].forEach(key => { if (r[key] && o[key]) Object.assign(r[key], o[key]); });
    }
    for (const ob of map.objects) {
      const o = b.objects.find(x => x.id === ob.id);
      if (!o) continue;
      ['rect', 'approach', 'lamp', 'belt'].forEach(key => { if (ob[key] && o[key]) Object.assign(ob[key], o[key]); });
      if (ob.stickers && o.stickers) Object.assign(ob.stickers.rect, o.stickers.rect);
      (ob.spots || []).forEach((sp, i) => o.spots && o.spots[i] && Object.assign(sp, o.spots[i]));
    }
    for (const z of map.zones) { const o = b.zones.find(x => x.id === z.id); if (o) Object.assign(z.rect, o.rect); }
    D.figures(S.baseFig);
    for (const [id, g] of Object.entries(S.baseGrowth)) D.growth(id, g);
    try { localStorage.removeItem(LS); } catch (e) { /* приватный режим */ }
    collect(); D.redraw();
    for (const it of S.items) if (it.agent) D.replace(it.agent);
    place(); fillNums();
    msg('вернул как в карте');
  }

  function save() {
    try { localStorage.setItem(LS, JSON.stringify({ sel: S.sel, patch: patch() })); } catch (e) { /* приватный режим */ }
  }

  function restore() {
    let raw = null;
    try { raw = localStorage.getItem(LS); } catch (e) { return; }
    if (!raw) return;
    let d;
    try { d = JSON.parse(raw); } catch (e) { return; }
    const n = Object.keys(d.patch || {}).filter(k => k !== 'build').length;
    if (!n) { S.sel = d.sel || S.sel; return; }
    loadPatch(JSON.stringify(d.patch));
    S.sel = d.sel || S.sel;
    msg('черновик восстановлен: разделов ' + n);
  }

  window.OFFICE_CALIB = {
    items: () => S.items, select, patch, load: loadPatch, reset,
    sel: () => S.sel, panel: () => S.panel,
  };
  build();
})();
