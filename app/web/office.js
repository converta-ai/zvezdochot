"use strict";
/* ============================================================
   Игровой режим «Офис» — сцена, автомат состояний, движение.

   Конверт владельца 08.09 + правка 09.09 («офис — режим, а не экран») и проектный
   дизайн-документ офиса. Своя реализация на DOM-спрайтах:
   атлас в background-image, кадр — background-position, ходьба — WAAPI по отрезкам
   маршрута. Движка со стороны нет и не будет (замеры в §3.1 документа).

   Правила, которые здесь соблюдаются буквально:
   * ни одной выдуманной цифры: нет источника — серый и подпись «нет данных»;
   * сцена живёт, пока включён игровой режим и вкладка видна, — панель поверх сцены
     её не останавливает;
   * последний снимок побеждает: у персонажа есть цель, а не очередь событий.
   ============================================================ */
(function () {

  const POLL_MS = 5000;          /* опрос снимка, пока вкладка видна */
  const BACKOFF = [5000, 10000, 20000, 30000];
  const MISS_LIMIT = 3;          /* три промаха подряд — «нет связи» */
  const WALK_PX_S = 120;         /* скорость шага в пикселях исходника */
  const FRAME_MS = 170;          /* кадр цикла ходьбы */
  const TYPE_MS = 190;           /* кадр «печатает» */
  const AWAY_TELEPORT_S = 30;    /* дольше — возвращаемся без ходьбы */
  const DISPATCH_MS = 3000;      /* сколько Арчи стоит у стола бота */
  const ROUND_MS = 3000;         /* сколько Димон стоит у стола на обходе */

  /* Номер сборки сцены: поднимается вручную при правке файлов офиса (см. office/README.md). */
  const BUILD = 'd88cd8', BUILT_AT = '23.11 15:48';

  const S = {
    on: false, built: false, man: null, map: null, snap: null, lastOk: null,
    agents: {}, timer: null, misses: 0, backoff: 0, hiddenAt: 0,
    scene: null, stage: null, chips: null, board: null, note: null, stampEl: null,
    debug: false, fake: {}, flourished: {}, seq: 0, dbgN: 0, trip: null, frozen: false,
    lifeTimer: null, lifeN: 0,
  };

  /* --------------------------------------------------- утилиты */

  const $ = (sel, root) => (root || document).querySelector(sel);
  const el = (tag, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; return e; };
  const pc = (v, total) => (v / total * 100) + '%';
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  /* Устойчивый выбор без случайности: одно и то же состояние — одно и то же место. */
  function hash(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
    return Math.abs(h);
  }

  /* Род — из манифеста (поле sex): «Влад свободна» было дефектом приёмки 09.09. */
  function human(state, st, id) {
    const f = sex(id) === 'f';
    switch (state) {
      case 'working': return st && st.card ? 'в работе' : 'отвечает';
      case 'review': return 'ждёт проверки';
      case 'assigned': return 'карточка назначена';
      case 'delivered': return f ? 'сдала' : 'сдал';
      case 'error': return 'ошибка';
      case 'off': return f ? 'не подключена' : 'не подключён';
      case 'unknown': return 'нет данных';
      case 'dispatching': return 'раздаёт задачу';
      default: return f ? 'свободна' : 'свободен';
    }
  }

  function sex(id) {
    const a = S.man && S.man.agents[id];
    return (a && a.sex) || 'm';
  }

  /* Короткая форма для мини-мониторов: в 75×39 px длинная фраза не влезает. */
  const SHORT = {
    working: 'в работе', review: 'на проверке', assigned: 'назначена',
    error: 'ошибка', unknown: 'нет данных', dispatching: 'раздаёт',
  };
  function shortState(state, id) {
    if (SHORT[state]) return SHORT[state];
    const f = sex(id) === 'f';
    if (state === 'delivered') return f ? 'сдала' : 'сдал';
    if (state === 'off') return f ? 'не подключена' : 'не подключён';
    return f ? 'свободна' : 'свободен';
  }

  function minutesSince(iso) {
    if (!iso) return null;
    const t = Date.parse(iso);
    if (!isFinite(t)) return null;
    return Math.max(0, Math.round((Date.now() - t) / 60000));
  }

  /* --------------------------------------------------- загрузка ассетов */

  async function load() {
    if (S.man && S.map) return true;
    try {
      const [man, map] = await Promise.all([
        fetch('office/sprites.json', { credentials: 'same-origin' }).then(r => r.json()),
        fetch('office/office-map-v2.json', { credentials: 'same-origin' }).then(r => r.json()),
      ]);
      S.man = man; S.map = map;
      return true;
    } catch (e) {
      console.warn('office: ассеты не загрузились', e);
      return false;
    }
  }

  /* --------------------------------------------------- штамп сборки */

  /* Строка в углу сцены отвечает на один вопрос: из чего собрано то, что открыто
     ПРЯМО СЕЙЧАС НА ЭТОМ устройстве. Номер сборки записан в пять мест: разметку,
     скрипт, стили, спрайты и карту. Разметку воркер не перехватывает вовсе (навигация
     идёт мимо него — см. заголовок sw.js), поэтому её номер — это то, что лежит на
     сервере; остальные четыре — то, что реально загрузил браузер. Разошлись — значит
     часть файлов пришла из кэша, и строка называет, какая именно.
     Слово «сборка» здесь не используется намеренно: так подписан штамп в подвале рейла,
     а он про другое — про коммит НА СЕРВЕРЕ (из /health). Здесь — про файлы НА УСТРОЙСТВЕ.
     Повод: 09.09 правка не доехала до телефона владельца, и снаружи это выглядело как
     «не сделано». Больше гадать не нужно — видно глазами. */

  function cssBuild() {
    if (!S.stage) return '';
    return getComputedStyle(S.stage).getPropertyValue('--office-build')
      .trim().replace(/^["']|["']$/g, '');
  }

  /* Версию воркера спрашиваем у него самого: важно, какой воркер СЕЙЧАС ведёт страницу,
     а не какой лежит на сервере. Старый воркер (до 09.09) на вопрос не отвечает — это
     тоже ответ, так и пишем. */
  function askWorker() {
    return new Promise(res => {
      const sw = navigator.serviceWorker;
      if (!sw || !sw.controller) return res(null);
      const ch = new MessageChannel();
      const t = setTimeout(() => res(null), 1500);
      ch.port1.onmessage = e => { clearTimeout(t); res(e.data || null); };
      try { sw.controller.postMessage({ q: 'build' }, [ch.port2]); }
      catch (e) { clearTimeout(t); res(null); }
    });
  }

  function stampText(sw) {
    const meta = document.querySelector('meta[name="office-build"]');
    const want = ((meta && meta.content) || '').trim();
    const mine = [
      ['скрипт', BUILD], ['стили', cssBuild()],
      ['спрайты', (S.man && S.man.build) || ''], ['карта', (S.map && S.map.build) || ''],
    ];
    const old = want ? mine.filter(pair => pair[1] !== want) : [];
    if (old.length) {
      return { stale: true, text: 'сцена ' + want + ' · устарело: '
        + old.map(pair => pair[0] + ' ' + (pair[1] || '—')).join(', ') + ' · обнови страницу' };
    }
    const has = !!(navigator.serviceWorker && navigator.serviceWorker.controller);
    const shell = sw && sw.shell ? String(sw.shell).replace(/^maxsquad-shell-/, '')
                                 : (has ? 'не отвечает' : 'нет');
    const mapv = S.map && S.map.version ? 'v' + S.map.version : '—';
    return {
      stale: has && !(sw && sw.shell),
      text: 'оболочка ' + shell + ' · карта ' + mapv + ' · сцена ' + BUILD + ' · ' + BUILT_AT,
    };
  }

  function refreshStamp() {
    if (!S.stampEl) return Promise.resolve('');
    return askWorker().then(sw => {
      const t = stampText(sw);
      S.stampEl.textContent = t.text;
      S.stampEl.classList.toggle('stale', t.stale);
      return t.text;
    });
  }

  /* --------------------------------------------------- сборка сцены */

  function build() {
    const stage = $('#office');
    if (!stage) return false;
    stage.innerHTML = '';
    S.stage = stage;

    const scene = el('div', 'oscene');
    scene.style.backgroundImage = `url(office/${S.map.asset})`;
    scene.id = 'oscene';
    stage.appendChild(scene);
    S.scene = scene;

    const chips = el('div', 'ochips');
    stage.appendChild(chips);
    S.chips = chips;

    /* живые экраны рабочих мест */
    for (const d of S.map.desks) {
      const scr = el('div', 'oscr');
      scr.dataset.agent = d.agent;
      scr.dataset.mapid = 'screen:' + d.id;
      put(scr, d.screen);
      scene.appendChild(scr);
    }
    for (const key of ['archie', 'dimon', 'misha']) {
      const r = S.map.rooms[key];
      if (!r || !r.screen) continue;
      const scr = el('div', 'oscr');
      scr.dataset.agent = r.agent;
      scr.dataset.mapid = 'screen:' + key;
      put(scr, r.screen);
      if (r.screen.z) scr.style.zIndex = r.screen.z;   /* иначе прячется под вырезкой стола */
      scene.appendChild(scr);
      if (r.screen2) {                       /* у Миши в каморке два монитора */
        const s2 = el('div', 'oscr');
        s2.dataset.agent = r.agent;
        s2.dataset.mapid = 'screen2:' + key;
        put(s2, r.screen2);
        scene.appendChild(s2);
      }
    }

    /* большой экран — табло звёзд */
    const big = S.map.objects.find(o => o.id === 'big_screen');
    if (big) {
      const b = el('div', 'oscr big');
      b.id = 'obig';
      b.dataset.mapid = 'obj:big_screen';
      put(b, big.rect);
      b.addEventListener('click', () => window.OFFICE_ACT && window.OFFICE_ACT(big.action));
      b.style.cursor = 'pointer';
      scene.appendChild(b);
    }

    /* доска kanban — живая целиком: нарисованное поле закрыто своим слоем */
    const kb = S.map.objects.find(o => o.id === 'kanban');
    if (kb) {
      const board = el('div', 'oboard');
      board.dataset.mapid = 'board';
      put(board, kb.stickers.rect);
      const kbLink = kb.action && kb.action.startsWith('open:') &&
        ((window.APP_CONFIG || {}).service_links || {})[kb.action.slice(5)];
      if (kbLink) {
        board.title = 'Доска Hermes';
        board.style.cursor = 'pointer';
        board.addEventListener('click', () => window.OFFICE_ACT && window.OFFICE_ACT(kb.action));
      }
      scene.appendChild(board);
      S.board = board;
    }

    /* объекты: лампа станка, конвейер, пар над кофе, качание футбола */
    const mach = S.map.objects.find(o => o.id === 'machine');
    if (mach) {
      const lamp = el('div', 'olamp'); lamp.id = 'olamp'; lamp.dataset.mapid = 'lamp'; put(lamp, mach.lamp);
      const belt = el('div', 'obelt'); belt.id = 'obelt'; belt.dataset.mapid = 'belt'; put(belt, mach.belt);
      belt.appendChild(el('i'));
      scene.appendChild(lamp); scene.appendChild(belt);
      hotspot(scene, mach.rect, mach.action, mach.title, null, 'obj:machine');
    }
    const coffee = S.map.objects.find(o => o.id === 'coffee');
    if (coffee) {
      const steam = el('div', 'osteam');
      put(steam, { x: coffee.rect.x + 26, y: coffee.rect.y + 6, w: 16, h: 16 });
      scene.appendChild(steam);
    }
    const foos = S.map.objects.find(o => o.id === 'foosball');
    if (foos) {
      const f = el('div', 'ofoos');
      f.dataset.mapid = 'obj:foosball';
      put(f, foos.rect);
      scene.appendChild(f);
    }
    const rack = S.map.objects.find(o => o.id === 'rack');
    if (rack) hotspot(scene, rack.rect, rack.action, rack.title, null, 'obj:rack');

    /* столы: клик — чат с агентом */
    for (const d of S.map.desks) hotspot(scene, d.rect, d.action, null, d.agent, 'hot:' + d.id);
    for (const key of ['archie', 'dimon', 'misha']) {
      const r = S.map.rooms[key];
      if (r) hotspot(scene, r.desk, r.action, null, r.agent, 'hot:' + key);
    }

    /* персонажи */
    for (const [id, a] of Object.entries(S.man.agents)) {
      /* Кадр двигаем transform'ом внутреннего <img>, а не background-position: смена
         кадра тогда идёт на компоновщике, без перерисовки масштабированного атласа. */
      const b = el('button', 'ospr');
      b.type = 'button';
      b.dataset.agent = id;
      const breath = el('div', 'ospr-breath');
      breath.style.animationDelay = (hash(id) % 2400) + 'ms';
      const flip = el('div', 'ospr-flip');
      const img = el('img', 'ospr-sheet');
      img.src = `office/${a.atlas}`;
      img.alt = '';
      img.draggable = false;
      img.style.width = (a.frames.length * 100) + '%';
      flip.appendChild(img);
      breath.appendChild(flip);
      b.appendChild(breath);
      const dot = el('div', 'odot');
      b.appendChild(dot);
      b.addEventListener('click', () => window.OFFICE_ACT && window.OFFICE_ACT('chat:' + id));
      scene.appendChild(b);
      S.agents[id] = {
        id, cfg: a, el: b, img: breath, flip, sheet: img, dot, pose: a.poses.stand_front,
        x: 0, y: 0, seat: null, cycle: null, anim: null, walk: null, seated: false,
      };
    }

    /* Вырезки переднего плана (стекло кабинета, стены): z по base_y, поэтому тот,
       кто стоит ближе к зрителю, остаётся сверху, а стоящий за стеклом — под ним. */
    for (const ov of (S.map.overlays || [])) {
      const img = el('img', 'oover');
      img.src = 'office/' + ov.asset;
      img.alt = '';
      img.draggable = false;
      put(img, ov.rect);
      img.style.zIndex = Math.round(ov.base_y);
      scene.appendChild(img);
    }

    S.note = el('div', 'onote');
    S.note.style.display = 'none';
    scene.appendChild(S.note);

    if (S.debug) buildDebug(scene);

    /* Штамп — последним ребёнком слоя, под чипами: на телефоне слой прокручивается,
       и position:sticky держит строку у нижнего края видимой области. */
    S.stampEl = el('div', 'ostamp');
    stage.appendChild(S.stampEl);
    refreshStamp();
    if (navigator.serviceWorker) {
      navigator.serviceWorker.addEventListener('controllerchange', refreshStamp);
      setTimeout(refreshStamp, 4000);   /* при первом заходе воркер захватывает страницу не сразу */
    }

    sizeText();
    window.addEventListener('resize', sizeText);
    S.built = true;
    return true;
  }

  function put(node, rect) {
    const W = S.map.width, H = S.map.height;
    node.style.left = pc(rect.x, W);
    node.style.top = pc(rect.y, H);
    node.style.width = pc(rect.w, W);
    node.style.height = pc(rect.h, H);
  }

  /* Кликабельная область объекта. Пустых кнопок не заводим: действие есть всегда. */
  function hotspot(scene, rect, action, title, agent, mapid) {
    if (!action) return null;
    /* open:<service> is clickable only when SERVICE_LINKS has a URL for it. */
    if (action.startsWith('open:') &&
        !(((window.APP_CONFIG || {}).service_links || {})[action.slice(5)])) return null;
    const b = el('button', 'ospr');
    b.type = 'button';
    if (mapid) b.dataset.mapid = mapid;
    b.style.background = 'transparent';
    put(b, rect);
    b.style.zIndex = 5;
    if (agent && S.man.agents[agent]) b.setAttribute('aria-label', S.man.agents[agent].name);
    else if (title) b.setAttribute('aria-label', title);
    b.addEventListener('click', () => window.OFFICE_ACT && window.OFFICE_ACT(action));
    scene.appendChild(b);
    return b;
  }

  /* Размер шрифта живых элементов считаем от ширины сцены: она резиновая. */
  function sizeText() {
    if (!S.scene) return;
    const w = S.scene.getBoundingClientRect().width || 1000;
    S.scene.style.setProperty('--ow', w + 'px');
    S.scene.querySelectorAll('.oscr').forEach(n => {
      /* Шрифт — по меньшей из двух мерок: общей для сцены и ширины самого экрана.
         Иначе «свободен» на узком мониторе Арчи ломается посреди слова. */
      const own = (n.getBoundingClientRect().width || 40) * 0.155;
      const common = w * (n.classList.contains('big') ? 0.0105 : 0.0072);
      n.style.fontSize = Math.max(5, Math.min(common, n.classList.contains('big') ? common : own)) + 'px';
    });
    const bo = S.scene.querySelector('.oboard');
    if (bo) bo.style.fontSize = Math.max(6, w * 0.0085) + 'px';
    for (const a of Object.values(S.agents)) placeSprite(a);
  }

  /* --------------------------------------------------- спрайт: кадр, место, ходьба */

  function frameW(a) { return a.cfg.cell.w; }

  function setFrame(a, idx) {
    if (idx == null || idx < 0) return;
    a.pose = idx;
    const n = a.cfg.frames.length;
    a.sheet.style.transform = `translateX(${-idx / n * 100}%)`;
  }

  function scaleOf(a) {
    return (S.man.scene_base_px / S.man.atlas_base_px) * ((a.cfg && a.cfg.growth) || 1);
  }

  /* Ставит спрайт: ноги в точке (x,y) исходника, либо посадка обрезкой кадра. */
  function placeSprite(a) {
    const W = S.map.width, H = S.map.height, s = scaleOf(a), c = a.cfg.cell;
    a.el.style.width = pc(c.w * s, W);
    a.el.style.left = pc(a.x - a.cfg.anchor.x * s, W);
    a.el.style.zIndex = Math.round(a.y);
    a.el.style.height = pc(c.h * s, H);
    const f = a.cfg.frames[a.pose];
    if (a.seated) {
      /* Видна верхняя доля кадра, низ срезан по спинке кресла. Режем clip-path'ом:
         кнопка остаётся полного размера, поэтому точка состояния над головой не срезается. */
      const vis = (f.oy + f.h * (a.seat.crop || S.man.seat_crop)) * s;
      a.el.style.top = pc(a.y - vis, H);
      a.img.style.clipPath = `inset(0 0 ${(1 - vis / (c.h * s)) * 100}% 0)`;
    } else {
      a.el.style.top = pc(a.y - a.cfg.anchor.y * s, H);
      a.img.style.clipPath = '';
    }
    /* точка состояния — над головой, внутри кнопки (едет вместе с ней) */
    a.dot.style.width = (14 / (c.w * s) * 100) + '%';
    a.dot.style.paddingTop = (14 / (c.w * s) * 100) + '%';
    a.dot.style.left = ((a.cfg.anchor.x * s - 7) / (c.w * s) * 100) + '%';
    a.dot.style.top = ((f.oy * s - 22) / (c.h * s) * 100) + '%';
  }

  /* Кадры всех идущих гоняет один тикер: десять таймеров по 6 Гц давали заметный
     расход на слабой машине (замер 09.09), общий — 16 вызовов в секунду на всех. */
  let ticker = null;

  function stopCycle(a) {
    a.cycleFrames = null;
  }

  function playCycle(a, frames, ms) {
    if (!frames || !frames.length) { stopCycle(a); return; }
    setFrame(a, frames[0]);
    if (frames.length === 1) { stopCycle(a); return; }   /* один кадр — просто стоит */
    a.cycleFrames = frames;
    a.cycleIdx = 0;
    a.cycleMs = ms;
    a.cycleAt = Date.now();
    startTicker();
  }

  function startTicker() {
    if (ticker) return;
    ticker = setInterval(() => {
      const now = Date.now();
      let any = false;
      for (const a of Object.values(S.agents)) {
        if (!a.cycleFrames) continue;
        any = true;
        if (now - a.cycleAt < a.cycleMs) continue;
        a.cycleAt = now;
        a.cycleIdx = (a.cycleIdx + 1) % a.cycleFrames.length;
        setFrame(a, a.cycleFrames[a.cycleIdx]);
      }
      if (!any) { clearInterval(ticker); ticker = null; }
    }, 60);
  }

  function still(a, on) { a.el.dataset.still = on ? '1' : '0'; }

  /* Путь по графу проходов: ближайший узел к старту → BFS → ближайший к цели. */
  function nearestNode(x, y) {
    let best = null, bd = Infinity;
    for (const [id, n] of Object.entries(S.map.waypoints.nodes)) {
      const d = (n.x - x) ** 2 + (n.y - y) ** 2;
      if (d < bd) { bd = d; best = id; }
    }
    return best;
  }

  function graphPath(from, to) {
    if (from === to) return [from];
    const adj = {};
    for (const [a, b] of S.map.waypoints.edges) {
      (adj[a] = adj[a] || []).push(b);
      (adj[b] = adj[b] || []).push(a);
    }
    const prev = { [from]: null }, q = [from];
    while (q.length) {
      const cur = q.shift();
      if (cur === to) break;
      for (const nx of adj[cur] || []) if (!(nx in prev)) { prev[nx] = cur; q.push(nx); }
    }
    if (!(to in prev)) return [to];
    const out = [];
    for (let c = to; c; c = prev[c]) out.unshift(c);
    return out;
  }

  function routePoints(a, tx, ty, node) {
    const nodes = S.map.waypoints.nodes;
    const startId = nearestNode(a.x, a.y);
    const endId = node && nodes[node] ? node : nearestNode(tx, ty);
    const ids = graphPath(startId, endId);
    const pts = ids.map(id => nodes[id]).filter(Boolean);
    pts.push({ x: tx, y: ty });
    return pts;
  }

  /* Ходьба: WAAPI по отрезкам маршрута. Двигаем только transform — без layout.
     Новая цель обрывает старую: считаем, где персонаж оказался, и идём оттуда. */
  /* Шаг в сторону без графа проходов: маршрут пошёл бы через ближайший узел, а это
     метры пути ради двадцати пикселей. Для декорации простоя нужен именно короткий шаг. */
  function nudge(a, dx, dy, ms) {
    cancelWalk(a);
    const r = S.scene.getBoundingClientRect();
    const kx = r.width / S.map.width, ky = r.height / S.map.height;
    faceAndCycle(a, dx, dy);
    const seq = ++S.seq;
    a.walkSeq = seq;
    return new Promise(resolve => {
      a.anim = a.el.animate(
        [{ transform: 'translate(0,0)' }, { transform: `translate(${dx * kx}px, ${dy * ky}px)` }],
        { duration: ms, easing: 'ease-in-out', fill: 'forwards' });
      a.anim.onfinish = () => {
        if (a.walkSeq !== seq) return resolve(false);
        a.x += dx; a.y += dy;
        dropAnim(a);
        stopCycle(a);
        placeSprite(a);
        resolve(true);
      };
    });
  }

  function walkTo(a, tx, ty, opt) {
    const o = opt || {};
    cancelWalk(a);
    if (o.teleport || !a.placed || reduced()) { land(a, tx, ty, o); return Promise.resolve(); }
    a.seated = false;
    a.el.style.overflow = '';
    a.img.style.height = '100%';
    setBadge(a, o);
    const pts = routePoints(a, tx, ty, o.node);
    const seq = ++S.seq;
    a.walkSeq = seq;
    return new Promise(resolve => {
      const step = (i) => {
        if (a.walkSeq !== seq) return;
        if (i >= pts.length) { land(a, tx, ty, o); resolve(); return; }
        const p = pts[i];
        const dx = p.x - a.x, dy = p.y - a.y;
        const dist = Math.hypot(dx, dy);
        if (dist < 2) { step(i + 1); return; }
        const ms = Math.max(120, dist / WALK_PX_S * 1000);
        faceAndCycle(a, dx, dy);
        const r = S.scene.getBoundingClientRect();
        const kx = r.width / S.map.width, ky = r.height / S.map.height;
        const frames = [{ transform: 'translate(0,0)' },
                        { transform: `translate(${dx * kx}px, ${dy * ky}px)` }];
        const conf = { duration: ms, easing: 'linear', fill: 'forwards' };
        a.anim = a.el.animate(frames, conf);
        a.from = { x: a.x, y: a.y, to: p, ms };
        a.anim.onfinish = () => {
          if (a.walkSeq !== seq) return;
          a.x = p.x; a.y = p.y;
          dropAnim(a);
          placeSprite(a);
          step(i + 1);
        };
      };
      step(0);
    });
  }

  function reduced() {
    return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  function dropAnim(a) {
    if (a.anim) { a.anim.cancel(); a.anim = null; }
    a.from = null;
  }

  function faceAndCycle(a, dx, dy) {
    const p = a.cfg.poses;
    const horizontal = Math.abs(dx) > Math.abs(dy) * 1.2;
    let seq, flip = false;
    if (horizontal && p.walk_side.length) {
      seq = p.walk_side;
      const facingRight = a.cfg.side_facing === 'right';
      flip = dx > 0 ? !facingRight : facingRight;
    } else if (dy < 0 && p.walk_back.length) {
      seq = p.walk_back;
    } else if (p.walk_front.length) {
      seq = p.walk_front;
    } else {
      seq = [p.stand_front];
    }
    a.flip.style.transform = flip ? 'scaleX(-1)' : '';
    still(a, true);
    playCycle(a, seq, FRAME_MS);
  }

  function land(a, x, y, o) {
    cancelWalk(a);
    a.x = x; a.y = y;
    a.flip.style.transform = '';
    applyPose(a, o || {});
    placeSprite(a);
  }

  function cancelWalk(a) {
    if (a.anim && a.from) {
      const p = a.from;
      const t = clamp((a.anim.currentTime || 0) / p.ms, 0, 1);
      a.x = p.x + (p.to.x - p.x) * t;
      a.y = p.y + (p.to.y - p.y) * t;
    }
    dropAnim(a);
    a.walkSeq = null;
  }

  /* Поза на месте: сидит / стоит / печатает / с кружкой. */
  /* Разворот на месте. Ходьба зеркалит спрайт сама (faceAndCycle), но у стоящего
     разворота не было: двое у кофе стояли рядом и смотрели в одну сторону, будто не
     знакомы (приёмка 09.09). Боковой кадр + scaleX(-1) по стороне из карты. */
  function setFacing(a, facing) {
    const p = a.cfg.poses;
    if (facing !== 'left' && facing !== 'right') { a.flip.style.transform = ''; return false; }
    const right = a.cfg.side_facing === 'right';
    a.flip.style.transform = (facing === 'right') !== right ? 'scaleX(-1)' : '';
    if (p.stand_side != null) { setFrame(a, p.stand_side); return true; }
    return false;
  }

  function applyPose(a, o) {
    const p = a.cfg.poses;
    stopCycle(a);
    still(a, false);
    a.seated = !!o.seat;
    a.seat = o.seat || null;
    if (o.seat) {
      /* Кресло спинкой к зрителю — кадр «сидит спиной»; сиденьем к зрителю (Арчи, Димон)
         кадра «сидит спереди» на листах нет, поэтому обрезаем кадр «стойка спереди». */
      const back = o.seat.view === 'back';
      const idx = back ? (p.sit_back != null ? p.sit_back : p.sit_side)
                       : (p.idle_front != null ? p.idle_front : p.stand_front);
      if (o.typing && back && p.type.length > 1) playCycle(a, p.type, TYPE_MS);
      else setFrame(a, back && o.typing && p.type.length ? p.type[0] : idx);
    } else if (o.pose != null) {
      setFrame(a, o.pose);
    } else {
      setFrame(a, p.stand_front);
    }
    if (!o.seat) setFacing(a, o.facing);
    setBadge(a, o);
    placeSprite(a);
  }

  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  /* Сценка занимает персонажа до конца: снимок её не перебивает, пока состояние то же.
     Сменилось состояние — сценка снимается, работает обычная цель (§1.6). */
  function busyKeep(a, kind, state) {
    if (!a.busy) return false;
    if (a.busy.kind === kind && a.busy.state === state) return true;
    a.busy = null;
    return false;
  }

  /* Арчи раздал карточку: вышел к столу бота, постоял, вернулся в кабинет (§1.3). */
  async function dispatchTrip(a, spot, home, label) {
    a.busy = { kind: 'dispatch', state: 'dispatching' };
    await walkTo(a, spot.x, spot.y, { node: spot.node, dot: 'working', label });
    await sleep(DISPATCH_MS);
    if (!a.busy || a.busy.kind !== 'dispatch') return;
    await walkTo(a, home.seat.x, home.seat.y, { seat: home.seat, dot: 'working', label });
    if (a.busy && a.busy.kind === 'dispatch') a.busy = null;
  }

  /* Димон обходит столы бригады, пока у ботов есть карточки в работе (§1.3). */
  async function roundTrip(a, desks, home, label) {
    a.busy = { kind: 'round', state: 'working' };
    for (const d of desks) {
      if (!a.busy || a.busy.kind !== 'round') return;
      await walkTo(a, d.stand.x, d.stand.y, { node: d.stand.node, dot: 'working', label });
      await sleep(ROUND_MS);
    }
    if (!a.busy || a.busy.kind !== 'round') return;
    await walkTo(a, home.seat.x, home.seat.y, { seat: home.seat, typing: true, dot: 'working', label });
    if (a.busy && a.busy.kind === 'round') a.busy = null;
  }

  /* Цвет точки и подпись ставим сразу — по дороге к стойке ошибка уже видна (§1.4). */
  function setBadge(a, o) {
    a.el.style.opacity = o.gray ? '.85' : '';
    a.sheet.style.filter = o.gray ? 'grayscale(1)' : '';
    a.el.setAttribute('aria-label', o.label || a.cfg.name);
    a.el.title = o.label || a.cfg.name;
    a.dot.dataset.s = o.dot || 'idle';
    a.dot.style.display = o.dot && o.dot !== 'idle' ? '' : 'none';
  }

  /* --------------------------------------------------- где кто стоит */

  function deskOf(id) { return S.map.desks.find(d => d.agent === id); }
  function roomOf(id) {
    for (const [k, r] of Object.entries(S.map.rooms)) if (r.agent === id) return r;
    return null;
  }

  /* Зона отдыха: места разбираются без повторов и без случайности (§1.7).
     Раньше двое могли встать в одну точку — приёмка 09.09, дефект 4. */
  function loungeSpots() {
    const out = [];
    for (const o of S.map.objects) {
      if (!o.spots) continue;
      if (['coffee', 'sofa', 'foosball', 'plants'].includes(o.id))
        for (const sp of o.spots) out.push({ ...sp, from: o.id });
    }
    return out;
  }

  /* Прямоугольник спрайта на сцене, если поставить его ногами в точку (x, y).
     Сужаем на 15 %: у кадра по краям прозрачные поля, вплотную они не мешают. */
  function spriteBox(id, x, y) {
    const a = S.man.agents[id];
    const s = scaleOf({ cfg: a });
    const w = a.cell.w * s * 0.7, h = a.cell.h * s * 0.7;
    return { x: x - w / 2, y: y - h, w, h };
  }

  function overlaps(a, b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  }

  /* Место занято, если спрайт на нём налезет на уже стоящего. Мест меньше, чем агентов —
     значит кому-то места нет: он остаётся у своего стола, а не встаёт поверх соседа
     (приёмка 09.09, п. 4). */
  function assignLounge(ids, sinceOf) {
    const spots = loungeSpots();
    const taken = [];
    const out = {};
    for (const id of ids.slice().sort()) {
      const want = spots.length ? hash(id + '|' + (sinceOf[id] || '')) % spots.length : 0;
      for (let k = 0; k < spots.length; k++) {
        const sp = spots[(want + k) % spots.length];
        if (taken.some(t => t.spot === sp)) continue;
        const box = spriteBox(id, sp.x, sp.y);
        if (taken.some(t => overlaps(box, t.box))) continue;
        taken.push({ spot: sp, box, id });
        out[id] = sp;
        break;
      }
    }
    S.lounge = out;
    S.loungeTaken = taken;
    return out;
  }

  /* Цель персонажа по состоянию из снимка. Последний снимок побеждает. */
  function targetOf(id, st) {
    const a = S.agents[id];
    if (!a) return null;
    const p = a.cfg.poses;
    const desk = deskOf(id), room = roomOf(id);
    const state = st.state || 'unknown';
    const name = a.cfg.name;
    const mins = minutesSince(st.since);
    const suffix = mins != null && state === 'working' ? `, ${mins} мин` : '';
    const label = `${name} — ${human(state, st, id)}${suffix}`;
    const home = desk || room;

    if (state === 'off' || state === 'unknown') {
      const spot = home && home.stand ? home.stand : { x: 1200, y: 1270 };
      return { x: spot.x, y: spot.y, gray: true, dot: state, label:
        `${name} — ${human(state, st, id)}${st.why ? ': ' + st.why : ''}`, freeze: true };
    }
    if (state === 'error') {
      const rack = S.map.objects.find(o => o.id === 'rack');
      const spot = id === 'dsh' && room ? room.stand : (rack ? rack.approach : home.stand);
      return { x: spot.x, y: spot.y, dot: 'error', label:
        `${name} — ошибка${st.error && st.error.why ? ': ' + st.error.why : ''}`, node: spot.node };
    }
    if (state === 'working' || state === 'review') {
      const seat = home.seat;
      return { x: seat.x, y: seat.y, seat, typing: state === 'working',
        dot: state === 'working' ? 'working' : 'review', label };
    }
    if (state === 'assigned') {
      return { x: home.stand.x, y: home.stand.y, node: home.stand.node, dot: 'idle', label };
    }
    if (state === 'delivered') {
      return { x: home.seat.x, y: home.seat.y, seat: home.seat, dot: 'delivered', label,
        flourish: st.card && st.card.id };
    }
    if (state === 'dispatching') {
      const to = st.to && deskOf(st.to);
      const spot = to ? to.stand : (room ? room.stand : home.stand);
      return { x: spot.x, y: spot.y, node: spot.node, dot: 'working', label, back: room };
    }
    /* idle */
    if (id === 'orchestrator' || id === 'hermes-dimon' || id === 'dsh') {
      const seat = room.seat;
      return { x: seat.x, y: seat.y, seat, dot: 'idle', label };
    }
    const sp = (S.lounge || {})[id];
    if (!sp) return { x: home.stand.x, y: home.stand.y, node: home.stand.node, dot: 'idle', label };
    return { x: sp.x, y: sp.y, dot: 'idle', label, mug: sp.from === 'coffee',
             facing: sp.facing, spot: sp };
  }

  /* --------------------------------------------------- применение снимка */

  function apply(snap) {
    S.snap = snap;
    if (S.frozen) { live(snap); return; }
    const agents = snap.agents || {};
    const idleIds = [], sinceOf = {};
    for (const id of Object.keys(S.agents)) {
      const st = S.debug && S.fake[id] ? S.fake[id] : (agents[id] || {});
      const home = deskOf(id);
      if (home && (st.state || 'unknown') === 'idle') { idleIds.push(id); sinceOf[id] = st.since || ''; }
    }
    assignLounge(idleIds, sinceOf);

    for (const [id, a] of Object.entries(S.agents)) {
      const st = S.debug && S.fake[id] ? S.fake[id] : (agents[id] || { state: 'unknown', why: 'агента нет в снимке' });

      /* Арчи вышел раздать карточку, Димон обходит столы — сценка идёт до конца */
      if (busyKeep(a, 'dispatch', st.state) || busyKeep(a, 'round', st.state)
          || busyKeep(a, 'flourish', st.state)) continue;
      if (st.state === 'dispatching' && id === 'orchestrator') {
        const to = st.to && deskOf(st.to);
        const room = roomOf(id);
        const key = (st.card && st.card.id) || st.to || '';
        if (to && room && S.trip !== key) {
          S.trip = key;
          dispatchTrip(a, to.stand, room, `${a.cfg.name} — раздаёт задачу`);
          continue;
        }
      }
      if (st.state === 'working' && id === 'hermes-dimon') {
        const busyIds = (snap.board && snap.board.running_assignees) || [];
        const desks = S.map.desks.filter(d => busyIds.includes(d.agent));
        const room = roomOf(id);
        if (desks.length && room) { roundTrip(a, desks, room, `${a.cfg.name} — обходит столы`); continue; }
      }

      const t = targetOf(id, st);
      if (!t) continue;
      const moved = Math.hypot(t.x - a.x, t.y - a.y) > 3;
      const opts = {
        seat: t.seat, typing: t.typing, gray: t.gray, dot: t.dot, label: t.label, facing: t.facing,
        pose: t.mug ? a.cfg.poses.mug
              : (t.spot ? (a.cfg.poses.idle_front != null ? a.cfg.poses.idle_front
                                                          : a.cfg.poses.stand_front) : undefined),
      };
      a.spot = t.spot || null;          /* место отдыха — единственное, где живёт простой */
      a.facing = t.facing || null;
      if (t.freeze) { cancelWalk(a); applyPose(a, opts); placeSprite(a); a.placed = true; continue; }
      if (!a.placed) { land(a, t.x, t.y, opts); a.placed = true; }
      else if (moved) walkTo(a, t.x, t.y, { ...opts, node: t.node });
      else applyPose(a, opts);
      if (t.flourish && !S.flourished[t.flourish] && !document.hidden) {
        S.flourished[t.flourish] = true;
        a.busy = { kind: 'flourish', state: 'delivered' };
        flourish(a, opts).then(() => { if (a.busy && a.busy.kind === 'flourish') a.busy = null; });
      }
    }
    live(snap);
  }

  /* Живые элементы отдельно от людей: в калибровке снимок продолжает обновлять
     экраны, доску и чипы, но персонажей не трогает — иначе поза и место уезжают
     из-под рук (конверт 09.09, §3). */
  function live(snap) {
    screens(snap);
    board(snap);
    objects(snap);
    chips(snap);
    S.scene.classList.remove('gray');
    note(null);
  }

  /* Сценка «сдал»: дошёл до доски, повесил стикер, вернулся (§1.5). */
  async function flourish(a, back) {
    const kb = S.map.objects.find(o => o.id === 'kanban');
    if (!kb || !kb.approach) return;
    await walkTo(a, kb.approach.x, kb.approach.y, { node: kb.approach.node });
    await new Promise(r => setTimeout(r, 500));
    if (S.snap) board(S.snap);
    await walkTo(a, back && back.seat ? back.seat.x : a.x, back && back.seat ? back.seat.y : a.y,
      { ...back, node: null });
  }

  /* --------------------------------------------------- жизнь простоя

     Сегодня агенты свободны, доска пуста, и сцена честно показывает пустой день —
     но выглядит стоп-кадром (приёмка 09.09). Здесь декорация и только она.

     Граница жёсткая, чтобы не спорить с запретом выдумывать данные:
     * движение ПО ДЕЛУ идёт от снимка и живёт в apply();
     * движение ПРОСТОЯ — только для того, кто уже стоит в зоне отдыха, только шаг
       в сторону, разворот к соседу и глоток из кружки;
     * ни стола, ни доски, ни станка, ни стойки оно не касается и работу не изображает:
       по нему нельзя прочитать «агент что-то делает».
     Пришёл новый снимок — цель побеждает: walkTo/applyPose снимают сценку на полуслове. */

  const LIFE_MS = 5200;              /* как часто пробуем расшевелить кого-нибудь */
  const LIFE_STEP = 34;              /* шаг в сторону, пикселей исходника */

  function lifeCandidates() {
    return Object.values(S.agents).filter(a =>
      a.spot && a.placed && !a.busy && !a.anim && !a.seated && !a.living);
  }

  /* Сосед в пределах видимости — к нему и поворачиваемся. */
  function neighbourOf(a) {
    let best = null, bd = 1e9;
    for (const b of Object.values(S.agents)) {
      if (b === a || !b.spot) continue;
      const d = Math.hypot(b.x - a.x, b.y - a.y);
      if (d < bd && d < 320) { bd = d; best = b; }
    }
    return best;
  }

  async function lifeScene(a, kind) {
    /* Граница живёт здесь, а не в отборе кандидатов: правило не должно обходиться
       тем, что сценку позвали напрямую (в том числе из проверки). */
    if (!a || a.living || !a.spot || a.seated || a.busy) return false;
    a.living = true;
    try {
      if (kind === 'turn') {
        const n = neighbourOf(a);
        if (!n) return false;
        const to = n.x > a.x ? 'right' : 'left';
        if (!setFacing(a, to)) return false;
        await sleep(3600);
        if (a.living) applyPose(a, { facing: a.facing, pose: a.cfg.poses.idle_front });
        return true;
      }
      if (kind === 'mug') {
        const mug = a.cfg.poses.mug;
        if (mug == null) return false;
        setFrame(a, mug);
        await sleep(3000);
        if (a.living) applyPose(a, { facing: a.facing });
        return true;
      }
      /* шаг в сторону и обратно — только если там никого не задеваем */
      const first = (hash(a.id + S.lifeN) % 2) ? 1 : -1;
      let dx = 0;
      for (const dir of [first, -first]) {
        const box = spriteBox(a.id, a.x + LIFE_STEP * dir, a.y);
        const clash = Object.values(S.agents).some(b =>
          b !== a && b.spot && overlaps(box, spriteBox(b.id, b.x, b.y)));
        if (!clash) { dx = LIFE_STEP * dir; break; }
      }
      if (!dx) return false;          /* тесно с обеих сторон — стоим смирно */
      if (!await nudge(a, dx, 0, 620)) return false;
      await sleep(900);
      if (!a.living) return true;
      await nudge(a, -dx, 0, 620);
      if (a.living) applyPose(a, { facing: a.facing });
      return true;
    } finally {
      a.living = false;
    }
  }

  function lifeTick() {
    if (!S.on || document.hidden || S.frozen || reduced()) return;
    const c = lifeCandidates();
    if (!c.length) return;
    S.lifeN = (S.lifeN || 0) + 1;
    const a = c[hash('life' + S.lifeN) % c.length];
    const kinds = ['step', 'turn', 'mug'];
    lifeScene(a, kinds[hash(a.id + 'k' + S.lifeN) % kinds.length]);
  }

  /* --------------------------------------------------- живые элементы */

  function screens(snap) {
    const agents = snap.agents || {};
    S.scene.querySelectorAll('.oscr[data-agent]').forEach(n => {
      const id = n.dataset.agent, a = S.man.agents[id], st = agents[id];
      if (!a) return;
      if (!st) { n.innerHTML = `<b>${a.name.split(' ')[0]}</b><span class="om">нет данных</span>`; return; }
      const stars = st.stars && st.stars.total ? ` <span class="om">★ ${st.stars.total}</span>` : '';
      const short = a.name.split(' ')[0];
      n.innerHTML = `<b>${short}</b><span class="om">${shortState(st.state, id)}</span>${stars}`;
    });
    const big = $('#obig');
    if (!big) return;
    const rows = Object.entries(agents)
      .map(([id, st]) => ({ name: (S.man.agents[id] || {}).name || id,
                            total: (st.stars && st.stars.total) || 0,
                            done: st.done_today || 0 }))
      .sort((x, y) => y.total - x.total || y.done - x.done);
    const anyStars = rows.some(r => r.total > 0);
    const b = snap.board || {};
    big.innerHTML = '<div class="oh">Табло бригады</div>' +
      (anyStars
        ? rows.slice(0, 6).map(r => `<div class="orow"><span>${r.name}</span><span>★ ${r.total}</span></div>`).join('')
        : '<div class="oempty">оценок пока нет</div>') +
      `<div class="orow"><span>сдано сегодня</span><span>${b.done_today || 0}</span></div>` +
      `<div class="orow"><span>в работе</span><span>${b.running || 0}</span></div>`;
  }

  /* Доска: стикеры только по данным. Ноль сдач — доска пустая. */
  function board(snap) {
    if (!S.board) return;
    const n = clamp((snap.board && snap.board.done_today) || 0, 0, 12);
    const src = (snap.sources && snap.sources.kanban) || {};
    S.board.innerHTML = '';
    if (!src.ok) {
      const e = el('div', 'oempty');
      e.textContent = 'kanban не отвечает';
      S.board.appendChild(e);
      return;
    }
    for (let i = 0; i < n; i++) {
      const st = el('div', 'ost');
      st.dataset.c = String(i % 4);
      S.board.appendChild(st);
    }
  }

  function objects(snap) {
    const lamp = $('#olamp'), belt = $('#obelt');
    const st = (snap.n8n && snap.n8n.state) || 'unknown';
    if (lamp) {
      lamp.dataset.s = st;
      lamp.title = st === 'unknown'
        ? 'n8n: ' + ((snap.n8n && snap.n8n.why) || 'нет данных')
        : (st === 'active' ? 'n8n: есть активные исполнения' : 'n8n: тихо');
    }
    if (belt) belt.dataset.s = st;
  }

  function chips(snap) {
    if (!S.chips) return;
    const agents = snap.agents || {};
    S.chips.innerHTML = '';
    for (const [id, a] of Object.entries(S.man.agents)) {
      const st = agents[id] || { state: 'unknown' };
      const c = el('button', 'ochip');
      c.type = 'button';
      c.dataset.s = st.state;
      c.innerHTML = `<i></i>${a.name} <span>${human(st.state, st, id)}</span>`;
      c.addEventListener('click', () => window.OFFICE_ACT && window.OFFICE_ACT('chat:' + id));
      S.chips.appendChild(c);
    }
  }

  /* Двое у одного объекта — раз в 20–40 с над одним из них пузырь с «…».
     Текста в пузыре нет намеренно: любая фраза была бы выдумкой (правило 8.2). */
  function bubbles() {
    if (!S.on || document.hidden || reduced()) return;
    const byObj = {};
    for (const [id, sp] of Object.entries(S.lounge || {})) {
      (byObj[sp.from] = byObj[sp.from] || []).push(id);
    }
    const pairs = Object.values(byObj).filter(list => list.length > 1);
    if (!pairs.length) return;
    const slot = Math.floor(Date.now() / 30000);
    for (const list of pairs) {
      const id = list.sort()[slot % list.length];
      const a = S.agents[id];
      if (!a || a.anim || a.busy) continue;
      const b = el('div', 'obub');
      b.textContent = '…';
      const s = scaleOf(a), f = a.cfg.frames[a.pose];
      b.style.left = pc(a.x - 10, S.map.width);
      b.style.top = pc(a.y - a.cfg.anchor.y * s + f.oy * s - 40, S.map.height);
      b.style.fontSize = Math.max(8, (S.scene.clientWidth || 900) * 0.012) + 'px';
      b.style.zIndex = Math.round(a.y) + 2;
      S.scene.appendChild(b);
      setTimeout(() => b.remove(), 3800);
    }
  }

  function note(text) {
    if (!S.note) return;
    if (!text) { S.note.style.display = 'none'; return; }
    S.note.style.display = '';
    S.note.innerHTML = text;
  }

  /* --------------------------------------------------- опрос */

  async function poll() {
    if (!S.on) return;
    try {
      const r = await fetch('/api/office/state', { credentials: 'same-origin' });
      if (!r.ok) throw new Error('http ' + r.status);
      const ct = r.headers.get('content-type') || '';
      if (!ct.includes('application/json')) throw new Error('не JSON: ' + ct);
      const snap = await r.json();
      S.misses = 0; S.backoff = 0; S.lastOk = new Date();
      apply(snap);
    } catch (e) {
      S.misses++;
      if (S.misses >= MISS_LIMIT) offline();
    } finally {
      schedule();
    }
  }

  function schedule() {
    clearTimeout(S.timer);
    if (!S.on || document.hidden) return;
    const ms = S.misses >= MISS_LIMIT
      ? BACKOFF[Math.min(S.backoff++, BACKOFF.length - 1)]
      : POLL_MS;
    S.timer = setTimeout(poll, ms);
  }

  /* Обрыв связи: серая сцена, штамп последнего состояния, анимации стоп (§1.6). */
  function offline() {
    S.scene.classList.add('gray');
    for (const a of Object.values(S.agents)) { stopCycle(a); still(a, true); cancelWalk(a); }
    const t = S.lastOk ? S.lastOk.toLocaleTimeString('ru-RU') : '—';
    note(`<b>Нет связи с сервером</b><span>последнее состояние ${t}</span>`);
  }

  /* --------------------------------------------------- отладка */

  function buildDebug(scene) {
    const bar = el('div', 'odebugbar');
    bar.textContent = 'ОТЛАДКА · состояния поддельные';
    scene.appendChild(bar);
    const box = el('div', 'odebug');
    box.innerHTML = '<h4>Состояния вручную</h4>';
    const states = ['—', 'idle', 'assigned', 'working', 'review', 'delivered', 'error', 'unknown', 'off'];
    for (const [id, a] of Object.entries(S.man.agents)) {
      const l = el('label');
      l.innerHTML = `<span>${a.name}</span>`;
      const sel = el('select');
      states.forEach(s => { const o = el('option'); o.value = s === '—' ? '' : s; o.textContent = s; sel.appendChild(o); });
      if (id === 'orchestrator') { const o = el('option'); o.value = 'dispatching'; o.textContent = 'dispatching'; sel.appendChild(o); }
      sel.addEventListener('change', () => {
        if (sel.value) S.fake[id] = { state: sel.value, card: { id: 'debug-' + id + '-' + (++S.dbgN) } };
        else delete S.fake[id];
        if (S.snap) apply(S.snap);
      });
      l.appendChild(sel);
      box.appendChild(l);
    }
    const row = el('div', 'orow');
    const b1 = el('button'); b1.textContent = 'сброс';
    b1.addEventListener('click', () => { S.fake = {}; box.querySelectorAll('select').forEach(s => s.value = ''); if (S.snap) apply(S.snap); });
    const b2 = el('button'); b2.textContent = 'обрыв связи';
    b2.addEventListener('click', () => { S.misses = MISS_LIMIT; offline(); });
    row.appendChild(b1); row.appendChild(b2);
    box.appendChild(row);
    scene.appendChild(box);
  }

  /* --------------------------------------------------- включение и выключение */

  /* Калибровка: файл грузится ТОЛЬКО по явному флагу — в обычном заходе его не
     существует ни в разметке, ни в сети. Скрытое сочетание Ctrl+Shift+K — то же самое
     для телефона-без-адресной-строки не годится, поэтому основной путь — ?calibrate=1. */
  let calibLoading = false;
  function loadCalibrator() {
    if (calibLoading || window.OFFICE_CALIB) return;
    calibLoading = true;
    const css = document.createElement('link');
    css.rel = 'stylesheet'; css.href = 'office-calibrate.css?v=' + BUILD;
    document.head.appendChild(css);
    const js = document.createElement('script');
    js.src = 'office-calibrate.js?v=' + BUILD;
    js.onerror = () => { calibLoading = false; console.warn('калибровка: файл не загрузился'); };
    document.head.appendChild(js);
  }
  document.addEventListener('keydown', e => {
    if (e.ctrlKey && e.shiftKey && (e.key === 'K' || e.key === 'k' || e.code === 'KeyK') && S.on) {
      e.preventDefault();
      loadCalibrator();
    }
  });

  async function enable() {
    if (S.on) return true;
    S.debug = /[?&]debug=1/.test(location.search);
    if (!await load()) return false;
    if (!S.built && !build()) return false;
    S.on = true;
    for (const a of Object.values(S.agents)) a.placed = false;
    clearInterval(S.bubbleTimer);
    S.bubbleTimer = setInterval(bubbles, 26000);
    clearInterval(S.lifeTimer);
    S.lifeTimer = setInterval(lifeTick, LIFE_MS);
    await poll();
    if (/[?&]calibrate=1/.test(location.search)) loadCalibrator();
    return true;
  }

  function disable() {
    S.on = false;
    clearTimeout(S.timer);
    clearInterval(S.bubbleTimer);
    clearInterval(S.lifeTimer);
    S.scene && S.scene.querySelectorAll('.obub').forEach(n => n.remove());
    if (ticker) { clearInterval(ticker); ticker = null; }
    for (const a of Object.values(S.agents)) { stopCycle(a); cancelWalk(a); }
  }

  document.addEventListener('visibilitychange', () => {
    if (!S.on) return;
    if (document.hidden) {
      S.hiddenAt = Date.now();
      clearTimeout(S.timer);
      for (const a of Object.values(S.agents)) { stopCycle(a); still(a, true); }
    } else {
      const away = (Date.now() - S.hiddenAt) / 1000;
      for (const a of Object.values(S.agents)) { still(a, false); if (away > AWAY_TELEPORT_S) a.placed = false; }
      poll();
    }
  });

  /* --------------------------------------------------- крючки калибровки

     Режим калибровки (office-calibrate.js) грузится только по флагу и живёт отдельным
     файлом. Здесь — то, что он не может знать сам: реестр подвижных элементов карты и
     раскладка их обратно на сцену. Одно место знания о карте на двоих, иначе реестр
     разойдётся с движком при первой же правке. */

  function mapItems() {
    const nm = id => (S.man.agents[id] && S.man.agents[id].name) || id;
    const tmp = id => (S.man.agents[id] && S.man.agents[id].sit_temporary)
      ? ' · кадр «сидит» временный' : '';
    const out = [];
    /* painted — рисуем ли мы этот прямоугольник сами. У остальных предмет запечён в фоне,
       и прямоугольник задаёт ТОЛЬКО область клика: ползунок размера его не изменит
       (Владелец потерял на этом время в первой калибровке). */
    const PAINTED = /^(screen2?:|board$|lamp$|belt$|obj:big_screen$)/;
    const add = (id, kind, group, label, obj, agent) =>
      obj && out.push({ id, kind, group, label, obj, agent: agent || null,
                        painted: kind === 'rect' && PAINTED.test(id) });

    for (const d of S.map.desks) {
      add('seat:' + d.id, 'anchor', 'Посадка', 'Кресло — ' + nm(d.agent) + tmp(d.agent), d.seat, d.agent);
      add('stand:' + d.id, 'anchor', 'Место стоя', 'У стола — ' + nm(d.agent), d.stand, d.agent);
      add('hot:' + d.id, 'rect', 'Клик по столу', 'Стол — ' + nm(d.agent), d.rect, d.agent);
      add('screen:' + d.id, 'rect', 'Живой экран', 'Монитор — ' + nm(d.agent), d.screen, d.agent);
    }
    for (const key of Object.keys(S.map.rooms)) {
      const r = S.map.rooms[key];
      add('seat:' + key, 'anchor', 'Посадка', 'Кресло — ' + nm(r.agent) + tmp(r.agent), r.seat, r.agent);
      add('stand:' + key, 'anchor', 'Место стоя', 'В кабинете — ' + nm(r.agent), r.stand, r.agent);
      add('hot:' + key, 'rect', 'Клик по столу', 'Стол — ' + nm(r.agent), r.desk, r.agent);
      add('screen:' + key, 'rect', 'Живой экран', 'Монитор — ' + nm(r.agent), r.screen, r.agent);
      add('screen2:' + key, 'rect', 'Живой экран', 'Второй монитор — ' + nm(r.agent), r.screen2, r.agent);
    }
    for (const o of S.map.objects) {
      add('obj:' + o.id, 'rect', 'Объекты', o.title || o.id, o.rect);
      add('approach:' + o.id, 'anchor', 'Объекты', 'Подход — ' + (o.title || o.id), o.approach);
      (o.spots || []).forEach((sp, i) => add('spot:' + o.id + ':' + i, 'anchor', 'Места отдыха',
        (o.title || o.id) + ' — место ' + (i + 1), sp));
      if (o.id === 'kanban' && o.stickers) add('board', 'rect', 'Доска', 'Живой слой доски', o.stickers.rect);
      if (o.id === 'machine') {
        add('lamp', 'rect', 'Объекты', 'Лампа станка', o.lamp);
        add('belt', 'rect', 'Объекты', 'Конвейер станка', o.belt);
      }
    }
    for (const z of S.map.zones) add('zone:' + z.id, 'rect', 'Зоны', z.title || z.id, z.rect);
    return out;
  }

  /* Разложить карту обратно на сцену: прямоугольники — по узлам с data-mapid,
     людей — placeSprite. Полная пересборка тут не годится: она стирает слой калибровки. */
  function redraw() {
    if (!S.built) return;
    for (const it of mapItems()) {
      if (it.kind !== 'rect') continue;
      const n = S.scene.querySelector('[data-mapid="' + it.id + '"]');
      if (n) put(n, it.obj);
    }
    const coffee = S.map.objects.find(o => o.id === 'coffee');
    const steam = S.scene.querySelector('.osteam');
    if (coffee && steam) put(steam, { x: coffee.rect.x + 26, y: coffee.rect.y + 6, w: 16, h: 16 });
    for (const a of Object.values(S.agents)) placeSprite(a);
    sizeText();
  }

  function seatOf(id) {
    const d = deskOf(id), r = roomOf(id);
    return { seat: (d && d.seat) || (r && r.seat) || null, stand: (d && d.stand) || (r && r.stand) || null };
  }

  /* Поза выделенного персонажа: стоит / сидит / идёт. Без этого посадку не откалибровать —
     её надо видеть (конверт 09.09, §3). */
  function devPose(id, kind) {
    const a = S.agents[id];
    if (!a) return null;
    cancelWalk(a); stopCycle(a);
    const { seat, stand } = seatOf(id);
    if (kind === 'sit' && seat) { a.x = seat.x; a.y = seat.y; applyPose(a, { seat }); }
    else {
      if (stand) { a.x = stand.x; a.y = stand.y; }
      applyPose(a, {});
      if (kind === 'walk') {
        const w = a.cfg.poses.walk_front;
        if (w && w.length > 1) playCycle(a, w, FRAME_MS);
      }
    }
    placeSprite(a);
    return { x: Math.round(a.x), y: Math.round(a.y), seated: a.seated };
  }

  function devReplace(id) {
    const a = S.agents[id];
    if (!a) return;
    const { seat, stand } = seatOf(id);
    if (a.seated && seat) { a.x = seat.x; a.y = seat.y; applyPose(a, { seat }); }
    else if (stand) { a.x = stand.x; a.y = stand.y; applyPose(a, {}); }
    placeSprite(a);
  }

  /* Общий рост фигур и рост одного персонажа — этим решается спор «увеличить людей
     или уменьшить стол» глазами, а не перепиской. */
  function devFigures(px) {
    S.man.scene_base_px = Math.max(80, Math.min(600, Math.round(px)));
    for (const id of Object.keys(S.agents)) devReplace(id);
    return S.man.scene_base_px;
  }
  function devGrowth(id, k) {
    const a = S.man.agents[id];
    if (!a) return null;
    a.growth = Math.max(0.3, Math.min(3, Math.round(k * 100) / 100));
    devReplace(id);
    return a.growth;
  }

  /* Габариты спрайта в координатах исходника — калибратор рисует ими рамку выделения. */
  function spriteRect(id) {
    const a = S.agents[id];
    if (!a) return null;
    const s = scaleOf(a), c = a.cfg.cell, f = a.cfg.frames[a.pose];
    const h = a.seated ? (f.oy + f.h * ((a.seat && a.seat.crop) || S.man.seat_crop)) * s : c.h * s;
    const top = a.seated ? a.y - h : a.y - a.cfg.anchor.y * s;
    return { x: a.x - a.cfg.anchor.x * s, y: top, w: c.w * s, h };
  }

  window.OFFICE = {
    enable, disable, isOn: () => S.on, state: S, stamp: refreshStamp,
    dev: {
      items: mapItems, redraw, pose: devPose, replace: devReplace,
      figures: devFigures, growth: devGrowth, spriteRect,
      freeze: on => {
        S.frozen = !!on;
        /* Заморозка обязана снимать и уже начатую сценку простоя: иначе персонаж
           доезжает шаг под руками у калибровки. */
        if (S.frozen) {
          for (const a of Object.values(S.agents)) {
            if (a.living) { a.living = false; cancelWalk(a); placeSprite(a); }
          }
        }
      },
      life: (id, kind) => lifeScene(S.agents[id], kind),
      lifeTick,
      snap: () => S.snap, put,
    },
  };

})();
