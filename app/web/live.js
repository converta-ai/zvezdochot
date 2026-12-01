/* Живой слой Max Squad.

   В приложении нет ни одной выдуманной записи: экраны без реальных данных
   показывают пустое состояние, заготовленных ответов не существует.

   Экран «Главный чат»: ветки лежат в базе, «Недавние чаты» — это они и только
   они, свежая сверху. «+» заводит ветку с собеседником или с проектом; проектную
   ветку ведёт Оркестратор, и в его контекст уходит бриф проекта и список его
   файлов. Прикреплённый файл сначала попадает в библиотеку, и только потом
   ссылка уходит в сообщение.

   Собеседники и проекты — из канона (решение владельца 07.09.2026):
   агенты по Agents/ROSTER.md + CHARACTERS.md (Арчи, Миша Deep, восемь ботов
   Hermes по профилям hermes-<роль>), проекты по Projects/<имя>/BRIEF.md. Своих
   карточек приложение не хранит; «Обновить из канона» — git pull и пересборка.

   Модели — только у Арчи, в его карточке (позиции primary / alt / fallback /
   gen_*); в ветке модель не выбирается. У остальных агентов модель ставит
   профиль обёртки и в приложении не показывается (решение 04.09.2026). */
(function () {
  'use strict';

  let PROJECTS = [];
  let OWNERS = [];
  let PENDING = [];      /* файлы, прикреплённые к ещё не отправленному сообщению */

  // ------------------------------------------------------------------ сеть

  /* redirect: 'manual' здесь — не мелочь. На протухшую сессию Cloudflare Access
     отвечает редиректом 302 на team-домен; в обычном режиме браузер идёт по нему
     сам, упирается в отсутствие CORS и роняет fetch с «Failed to fetch» — вместо
     плашки владелец видел тост «Не вышло». С manual тот же ответ приходит как
     type: 'opaqueredirect', и это однозначная примета входа: ни один маршрут
     /api редиректов не отдаёт (проверено 08.09.2026). */
  async function api(path, opts) {
    const res = await fetch(path, Object.assign({
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      redirect: 'manual'
    }, opts || {}));

    if (res.type === 'opaqueredirect' || res.status === 401 || res.redirected) {
      accessExpired(); throw new Error('сессия Access истекла');
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; }
    catch (e) {
      /* 5xx с не-JSON телом — сбой сервера или Cloudflare (он подставляет свою
         HTML-страницу 502), а не вход: вход приходит редиректом, см. выше.
         23.11.2026 упавший ответ агента (502) показал ложное «Сессия истекла». */
      if (res.status >= 500) {
        const err = new Error('сервер ответил HTTP ' + res.status);
        err.status = res.status;
        throw err;
      }
      accessExpired(); throw new Error('ответ не разобран — похоже на страницу входа');
    }
    if (!res.ok) {
      const err = new Error((data && data.detail) || ('HTTP ' + res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  /* Файл уходит телом запроса: имя — в параметре, разбор multipart не нужен. */
  async function upload(file, chatId) {
    const qs = '?name=' + encodeURIComponent(file.name) +
               (chatId ? '&chat_id=' + encodeURIComponent(chatId) : '');
    const res = await fetch('/api/library/upload' + qs, {
      method: 'POST',
      credentials: 'same-origin',
      redirect: 'manual',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    });
    if (res.type === 'opaqueredirect' || res.status === 401) {
      accessExpired(); throw new Error('сессия Access истекла');
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (!res.ok) throw new Error((data && data.detail) || ('HTTP ' + res.status));
    return data;
  }

  /* Access login form URL. Team domain and AUD are not secrets (Cloudflare reveals
     them in the redirect to anyone without a session). They arrive with
     /api/config.js at page load, while the session is still valid — after it
     expires every request to the app *is* that redirect. Without Access configured
     the button simply reloads the page. */
  const ACCESS_TEAM = (window.APP_CONFIG || {}).access_team_domain || '';
  const ACCESS_AUD = (window.APP_CONFIG || {}).access_aud || '';

  function accessLoginUrl() {
    const back = location.pathname + location.search + location.hash;
    if (!ACCESS_TEAM) return back || '/';
    return 'https://' + ACCESS_TEAM + '/cdn-cgi/access/login/' + location.host +
           (ACCESS_AUD ? '?kid=' + ACCESS_AUD + '&' : '?') +
           'redirect_url=' + encodeURIComponent(back);
  }

  /* Кнопка — ссылка на форму входа, а не перезагрузка: перезагрузку обслуживал
     service worker и отдавал оболочку из кэша, так что до формы владелец не
     доходил (баг 08.09.2026). Ссылка уходит на другой домен, и никакой воркер —
     в том числе старый, уже установленный на телефоне, — её не перехватывает. */
  function accessExpired() {
    if (document.getElementById('accessGate')) return;
    const d = document.createElement('div');
    d.id = 'accessGate';
    d.innerHTML = '<div class="gate-card"><h3>Сессия входа истекла</h3>' +
      '<p>Cloudflare Access попросит войти заново. Данные не потеряны.</p>' +
      '<a class="btn btn-primary" href="' + accessLoginUrl() + '">Войти снова</a></div>';
    document.body.appendChild(d);
  }

  const hhmm = iso => iso
    ? new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
    : '';

  const catIco = c => c === 'img' ? 'image' : c === 'vid' ? 'video' : c === 'aud' ? 'audio' : 'doc';

  // ------------------------------------- собеседники, модели, проекты, состав

  async function loadAgents() {
    const r = await api('/api/agents');
    AGENTS = r.items || [];
    window.AGENT_GROUPS = r.groups || [];
    if (r.canon) window.CANON = r.canon;
    AGENTS.forEach(a => {
      SPEAK[a.id] = {
        id: a.id, name: a.title, initials: a.initials, portrait: a.portrait || null,
        role: a.note, tone: a.connected ? 'gold' : 'ink',
        status: a.connected ? 'online' : 'offline'
      };
    });
  }

  async function loadProjects() {
    const r = await api('/api/projects');
    PROJECTS = r.items || [];
    DATA.projects = PROJECTS;
    if (r.canon) window.CANON = r.canon;
    PROJECTS.forEach(p => { PROJ[p.id] = { id: p.id, name: p.name }; });
  }

  /* Позиции моделей Арчи и живой каталог шлюза по модальностям */
  let ARCHIE_AT = 0;
  async function loadArchie() {
    window.ARCHIE = await api('/api/archie/models');
    ARCHIE_AT = Date.now();
  }

  /* Карточка Арчи открыта — каталог /model/info подтягивается свежим, но не чаще раза в минуту */
  async function agentMounted() {
    if (S.agentId !== 'orchestrator' || Date.now() - ARCHIE_AT < 60000) return;
    try { await loadArchie(); render(); }
    catch (e) { toast('Позиции моделей не загрузились: ' + e.message, 'no'); }
  }

  /* «Обновить из канона»: git pull в клоне + пересборка карточек проектов и агентов */
  async function canonRefresh(btn) {
    if (btn) { btn.disabled = true; }
    try {
      const r = await api('/api/canon/refresh', { method: 'POST' });
      await loadAgents(); await loadProjects(); await loadThreads(S.chatId);
      render();
      const head = (r.head || '').slice(0, 7);
      toast((r.pulled ? 'Канон обновлён ' : 'Pull не прошёл, карточки пересобраны из копии ') +
            head + ' · проектов ' + (r.projects | 0) + ', агентов ' + (r.agents | 0) +
            (r.error ? ' · ошибка: ' + r.error : ''), r.error || !r.pulled ? 'no' : undefined);
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
    if (btn) btn.disabled = false;
  }

  /* Экран H: аналитика — расход LiteLLM и GA4, оба живые */
  let AN_LOADED = false;

  function metricShell(id, src, title, series, opts) {
    const last = series[series.length - 1] || 0;
    const prev = series[series.length - 2] || 0;
    const delta = prev ? Math.abs((last - prev) / prev * 100) : 0;
    return Object.assign({
      id: id, src: src, title: title, series: series, on: true,
      value: 0, dec: 0, unit: '', note: '',
      delta: Math.round(delta * 10) / 10,
      dir: last >= prev ? 'up' : 'down', good: 'up'
    }, opts);
  }

  async function loadAnalytics() {
    const days = S.anDays || 7;
    const a = await api('/api/analytics?days=' + days);
    const out = [];
    const L = a.litellm || {};
    if (!L.error && L.daily) {
      const top = (L.models || []).slice(0, 3)
        .map(m => (m.model || '').split('/').pop()).join(', ');
      out.push(metricShell('llm', 'api', 'Расход на модели — LiteLLM',
        L.daily.map(d => d.spend), {
          value: L.total || 0, dec: 2, unit: '$', good: 'down',
          note: 'бюджет ' + nfmt(L.budget || 0, 0) + ' $ · график ' + days + ' дн · топ: ' + (top || '—')
        }));
    } else {
      out.push({ id: 'llm', src: 'api', title: 'Расход на модели — LiteLLM',
                 error: L.error || 'нет данных', on: true, series: [] });
    }
    const G = a.ga4 || {};
    if (G.disabled) {
      /* GA4 не настроен (GA4_PROPERTIES пуст) — плитки нет вовсе */
    } else if (!G.error && G.daily) {
      const props = (G.properties || [])
        .map(p => p.property + ' ' + p.users).join(' · ');
      out.push(metricShell('ga4', 'ga', 'GA4 — активные пользователи, ' + days + ' дн',
        G.daily.map(d => d.users), {
          value: (G.properties || []).reduce((s, p) => s + p.users, 0),
          note: props || '—'
        }));
    } else {
      out.push({ id: 'ga4', src: 'ga', title: 'GA4 — активные пользователи',
                 error: G.error || 'нет данных', on: true, series: [] });
    }
    S.metrics = out;
  }

  async function anMounted() {
    if (AN_LOADED) return;
    AN_LOADED = true;
    try {
      await loadAnalytics();
      render();
    } catch (e) {
      AN_LOADED = false;
      toast('Аналитика не загрузилась: ' + e.message, 'no');
    }
  }

  /* Детальные экраны (А2, 08.09): по одному запросу на вид и период, кэш сервера 10 минут */
  const AN_PENDING = {};
  async function loadAnalyticsDetail() {
    const kind = S.anKind === 'ga4' ? 'ga4' : 'litellm';
    const key = kind + ':' + (S.anDays || 7);
    window.AN_DETAIL = window.AN_DETAIL || {};
    if (window.AN_DETAIL[key] || AN_PENDING[key]) return;
    AN_PENDING[key] = true;
    try {
      window.AN_DETAIL[key] = await api('/api/analytics/' + kind + '?days=' + (S.anDays || 7));
    } catch (e) {
      window.AN_DETAIL[key] = { error: e.message };
    }
    delete AN_PENDING[key];
    if (S.route === 'andetail') render();
  }

  /* Журнал вызовов (кнопка «Журнал» на экране агентов). Позиция → версия →
     фактическая модель; старые слоты читаются по прежним названиям. */
  function posTitle(slot) {
    return (typeof POS_TITLES !== 'undefined' && POS_TITLES[slot]) || slot;
  }

  async function openJournalDialog() {
    if (document.getElementById('journalDialog')) return;
    let items = [];
    try { items = (await api('/api/journal?limit=50')).items || []; }
    catch (e) { toast('Журнал не загрузился: ' + e.message, 'no'); return; }
    const stName = { ok: 'ок', error: 'ошибка', interrupted: 'прерван',
                     running: 'выполняется', unknown: 'неизвестно' };
    const stCls = { ok: 'badge-mint', error: 'badge-coral', interrupted: 'badge-amber',
                    running: 'badge-gold', unknown: 'badge-mute' };
    const rows = items.map(j => {
      const who = (SPEAK[j.caller] || { name: j.caller }).name;
      const when = new Date(j.started_at).toLocaleString('ru-RU',
        { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
      const model = j.slot
        ? posTitle(j.slot) + ' v' + j.slot_version + ' → ' + (j.model || '')
        : (j.model || j.route || '—');
      const dur = j.duration_ms != null
        ? (j.duration_ms / 1000).toFixed(1).replace('.', ',') + ' с' : '—';
      return '<tr><td class="num">' + esc(when) + '</td><td>' + esc(who) + '</td>' +
        '<td>' + esc(model) + '</td>' +
        '<td><span class="badge ' + (stCls[j.status] || 'badge-mute') + '"><i></i>' +
          esc(stName[j.status] || j.status) + '</span>' +
        (j.error ? '<div class="hint-lt" style="margin-top:3px;max-width:240px">' +
          esc(String(j.error).slice(0, 120)) + '</div>' : '') + '</td>' +
        '<td class="num">' + dur + '</td></tr>';
    }).join('');
    const el = document.createElement('div');
    el.id = 'journalDialog';
    el.className = 'pick-wrap';
    el.innerHTML =
      '<div class="pick-card" style="width:min(780px,calc(100vw - 32px))" role="dialog" aria-label="Журнал вызовов">' +
        '<h3>Журнал вызовов</h3>' +
        '<div class="hint-lt" style="margin:-6px 0 10px">Каждый обмен: кто, на какой позиции и модели, чем закончился. Последние ' + items.length + '.</div>' +
        (items.length
          ? '<div style="max-height:60vh;overflow:auto"><table class="tbl">' +
            '<thead><tr><th>Когда</th><th>Кто</th><th>Позиция → модель</th><th>Статус</th><th>Время</th></tr></thead>' +
            '<tbody>' + rows + '</tbody></table></div>'
          : '<div class="kempty">Вызовов ещё не было</div>') +
        '<button class="btn btn-lt btn-block" style="margin-top:12px" data-cancel="1">Закрыть</button>' +
      '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', ev => {
      if (ev.target === el || ev.target.closest('[data-cancel]')) el.remove();
    });
  }

  /* Экран G: библиотека — счётчики, списки, загрузка, удаление */
  
  // ------------------------------------------------- Библиотека (партия Б)
  /* Двухпанельник по белому списку корней. Корни и листинги — /api/files/*,
     операции — POST /api/files/op, всё под Access. Состояние панелей и
     закладки — в localStorage устройства. */
  window.FM = window.FM || { roots: [], lists: {}, meta: null };
  const FM_LS = 'maxsquad.lib';
  let FM_STATE_LOADED = false;
  function fmSave() {
    try { localStorage.setItem(FM_LS, JSON.stringify({ panels: S.lib.panels, bookmarks: S.lib.bookmarks, active: S.lib.active })); }
    catch (e) { /* приватный режим */ }
  }
  /* Нижняя панель действий на телефоне: свёрнута / развёрнута (решение 23.11.2026).
     Меняются только атрибуты — действие, которое сейчас перерисует панель, возьмёт
     то же состояние из S.lib.barOpen. На компьютере атрибут ни на что не влияет. */
  function fmBarSet(open) {
    S.lib.barOpen = !!open;
    const bar = document.querySelector('.fm-actions'); if (!bar) return;
    bar.setAttribute('data-open', open ? '1' : '0');
    const tg = bar.querySelector('[data-fmbar]'); if (tg) tg.setAttribute('aria-expanded', String(!!open));
  }
  function fmLoadState() {
    if (FM_STATE_LOADED) return;
    FM_STATE_LOADED = true;
    try {
      const st = JSON.parse(localStorage.getItem(FM_LS) || 'null');
      if (st && st.panels) {
        ['L', 'R'].forEach(k => Object.assign(S.lib.panels[k], st.panels[k] || {}, { sel: null }));
        S.lib.bookmarks = st.bookmarks || [];
        S.lib.active = st.active === 'R' ? 'R' : 'L';
      }
    } catch (e) { /* пусто */ }
  }
  async function fmRoots() {
    if (window.FM.roots.length) return;
    const r = await api('/api/files/roots');
    window.FM.roots = r.items || [];
    window.FM.meta = r;
    ['L', 'R'].forEach(k => { if (!window.FM.roots.some(x => x.id === S.lib.panels[k].root)) { S.lib.panels[k].root = window.FM.roots[0].id; S.lib.panels[k].path = ''; } });
  }
  const FM_PENDING = {};
  async function fmLoad(id, force) {
    const p = S.lib.panels[id];
    const key = fmKey(p);
    const cached = window.FM.lists[key];
    if (!force && (FM_PENDING[key] || (cached && !cached.error && Date.now() - (cached.at || 0) < 20000))) return;
    FM_PENDING[key] = true;
    try {
      const r = await api('/api/files/list?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(p.path) + '&hidden=' + (p.hidden ? 'true' : 'false'));
      window.FM.lists[key] = { items: r.items || [], writable: !!r.writable, trash: !!r.trash, at: Date.now() };
    } catch (e) {
      window.FM.lists[key] = { items: [], error: e.message, writable: false };
      if ((e.status === 404 || e.status === 403) && p.path) { p.path = p.path.split('/').slice(0, -1).join('/'); delete FM_PENDING[key]; fmSave(); return fmLoad(id, true); }
    }
    delete FM_PENDING[key];
    if (S.route === 'library') render();
  }
  async function libMounted() {
    fmLoadState();
    try { await fmRoots(); } catch (e) { toast('Библиотека не загрузилась: ' + e.message, 'no'); return; }
    if (!document.querySelector('.fm')) render();
    fmLoad('L'); fmLoad('R');
  }
  /* После любой операции кэш листингов сбрасывается целиком: копия или
     восстановление меняют и те папки, которые сейчас не на экране. */
  function fmRefresh(which) {
    window.FM.lists = {};
    return Promise.all((which || ['L', 'R']).map(id => fmLoad(id, true)));
  }
  function fmGo(id, root, path) {
    const p = S.lib.panels[id];
    if (root) p.root = root;
    p.path = path || '';
    p.sel = null; p.q = '';
    S.lib.active = id;
    fmSave(); render(); fmLoad(id);
  }
  function fmOther(id) { return id === 'L' ? 'R' : 'L'; }
  function fmCurrent() { const id = S.lib.active; const p = S.lib.panels[id]; return { id, p, it: fmSel(p), L: fmList(p) }; }
  /* Выбор строки — без перерисовки экрана: иначе элемент под курсором
     пересоздаётся между кликами, и двойной клик до него не доходит. */
  function fmSelect(id, i) {
    S.lib.active = id; S.lib.panels[id].sel = i; fmSave();
    document.querySelectorAll('.fm-panel').forEach(pnl => pnl.setAttribute('data-active', pnl.getAttribute('data-fmpanel') === id ? '1' : '0'));
    document.querySelectorAll('[data-fmrow]').forEach(r =>
      r.setAttribute('aria-selected', String(r.getAttribute('data-fmrow') === id && +r.getAttribute('data-fmi') === i)));
    const fm = document.querySelector('.fm'); if (fm) fm.setAttribute('data-active', id);
    document.querySelectorAll('[data-fmtab]').forEach(b => b.setAttribute('aria-pressed', String(b.getAttribute('data-fmtab') === id)));
    const bar = document.querySelector('.fm-actions'); if (bar) bar.outerHTML = fmActionsHTML();
  }
  function fmOpen(id) {
    const p = S.lib.panels[id]; const it = fmSel(p);
    if (!it) return;
    if (it.type === 'dir') { fmGo(id, null, fmJoin(p.path, it.name)); return; }
    if (fmList(p) && fmList(p).trash) return;
    fmView(id);
  }
  function fmUp(id) { const p = S.lib.panels[id]; if (!p.path) return; fmGo(id, null, p.path.split('/').slice(0, -1).join('/')); }

  /* маленький диалог с полем ввода — вместо prompt() */
  function fmAsk(title, value, okText) {
    return new Promise(resolve => {
      const el = document.createElement('div');
      el.className = 'pick-wrap';
      el.innerHTML = '<div class="pick-card fm-ask" role="dialog"><h3>' + esc(title) + '</h3>' +
        '<input id="fmAskInput" aria-label="' + esc(title) + '" value="' + esc(value || '') + '" autocomplete="off" spellcheck="false">' +
        '<div style="display:flex;gap:8px"><button class="btn btn-primary" data-ok="1">' + esc(okText || 'Готово') + '</button>' +
        '<button class="btn btn-lt" data-cancel="1">Отмена</button></div></div>';
      document.body.appendChild(el);
      const inp = el.querySelector('#fmAskInput');
      inp.focus(); inp.select();
      const done = v => { el.remove(); resolve(v); };
      el.addEventListener('click', ev => { if (ev.target === el || ev.target.closest('[data-cancel]')) done(null); else if (ev.target.closest('[data-ok]')) done(inp.value.trim()); });
      inp.addEventListener('keydown', ev => { if (ev.key === 'Enter') done(inp.value.trim()); if (ev.key === 'Escape') done(null); });
    });
  }
  function fmConfirm(text, okText) {
    return new Promise(resolve => {
      const el = document.createElement('div');
      el.className = 'pick-wrap';
      el.innerHTML = '<div class="pick-card" role="dialog"><h3>' + esc(text) + '</h3>' +
        '<div style="display:flex;gap:8px;margin-top:6px"><button class="btn btn-coral" data-ok="1">' + esc(okText || 'Да') + '</button>' +
        '<button class="btn btn-lt" data-cancel="1">Отмена</button></div></div>';
      document.body.appendChild(el);
      el.addEventListener('click', ev => { if (ev.target === el || ev.target.closest('[data-cancel]')) { el.remove(); resolve(false); } else if (ev.target.closest('[data-ok]')) { el.remove(); resolve(true); } });
    });
  }

  async function fmOp(body, okText) {
    try {
      const r = await api('/api/files/op', { method: 'POST', body: JSON.stringify(body) });
      fmRefresh();
      if (okText) toast(okText);
      return r;
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); return null; }
  }
  async function fmAction(act) {
    const { id, p, it, L } = fmCurrent();
    const other = fmOther(id), po = S.lib.panels[other];
    switch (act) {
      case 'view': if (it && it.type === 'file') fmView(id); return;
      case 'edit': if (it && it.type === 'file') fmEdit(id); return;
      case 'copy': case 'move':
        if (!it) return;
        await fmOp({ op: act, root: p.root, path: fmJoin(p.path, it.name), dst_root: po.root, dst_path: po.path },
                   (act === 'copy' ? 'Скопировано в ' : 'Перенесено в ') + ((fmRoot(po.root) || {}).title || po.root));
        return;
      case 'mkdir': {
        const name = await fmAsk('Новая папка в ' + ((fmRoot(p.root) || {}).title || p.root) + (p.path ? ' / ' + p.path : ''), '', 'Создать');
        if (name) await fmOp({ op: 'mkdir', root: p.root, path: p.path, name }, 'Папка создана');
        return;
      }
      case 'rename': {
        if (!it) return;
        const name = await fmAsk('Новое имя', it.name, 'Переименовать');
        if (name && name !== it.name) await fmOp({ op: 'rename', root: p.root, path: fmJoin(p.path, it.name), name }, 'Переименовано');
        return;
      }
      case 'trash':
        if (!it) return;
        await fmOp({ op: 'delete', root: p.root, path: fmJoin(p.path, it.name) }, 'В корзине: ' + it.name + ' (' + ((window.FM.meta || {}).trash_days || 30) + ' дней на восстановление)');
        return;
      case 'restore':
        if (!it || !it.trash_id) return;
        try { const r = await api('/api/files/trash/' + it.trash_id + '/restore', { method: 'POST' }); fmRefresh(); toast('Восстановлено: ' + ((fmRoot(r.root) || {}).title || r.root) + ' / ' + r.path); }
        catch (e) { toast('Не вышло: ' + e.message, 'no'); }
        return;
      case 'purge':
        if (!it || !it.trash_id) return;
        if (!(await fmConfirm('Удалить «' + it.name + '» насовсем? Восстановить будет нельзя.', 'Удалить насовсем'))) return;
        try { await api('/api/files/trash/' + it.trash_id, { method: 'DELETE' }); fmRefresh(); toast('Удалено насовсем'); }
        catch (e) { toast('Не вышло: ' + e.message, 'no'); }
        return;
      case 'upload': { const inp = document.getElementById('fmUpload'); if (inp) inp.click(); return; }
      case 'download':
        if (!it || it.type !== 'file') return;
        window.location.href = '/api/files/raw?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(fmJoin(p.path, it.name)) + '&download=true';
        return;
      case 'journal': fmJournal(); return;
    }
  }
  async function fmUploadFiles(id, files) {
    const p = S.lib.panels[id];
    const L = fmList(p);
    if (!L || !L.writable) { toast('В эту папку загружать нельзя', 'no'); return; }
    let n = 0;
    for (const f of Array.from(files)) {
      try {
        await api('/api/files/upload?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(p.path) + '&name=' + encodeURIComponent(f.name),
                  { method: 'PUT', body: f, headers: { 'Content-Type': 'application/octet-stream' } });
        n++;
      } catch (e) { toast('Не загрузилось ' + f.name + ': ' + e.message, 'no'); }
    }
    if (n) toast('Загружено: ' + n + ' ' + plural(n, 'файл', 'файла', 'файлов'));
    fmRefresh([id]);
  }

  /* ---- просмотр ---- */
  function fmModal(cls, html) {
    const el = document.createElement('div');
    el.className = 'pick-wrap fm-modal';
    el.innerHTML = '<div class="fm-view-card ' + (cls || '') + '" role="dialog">' + html + '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', ev => { if (ev.target === el || ev.target.closest('[data-close]')) el.remove(); });
    return el;
  }
  const FM_CODE_EXT = ['js', 'mjs', 'ts', 'py', 'sh', 'bash', 'yml', 'yaml', 'json', 'toml', 'ini', 'css', 'sql', 'go', 'rs', 'java', 'c', 'h', 'cpp', 'php', 'rb', 'xml', 'env', 'conf', 'cfg', 'service'];
  function fmKind(name) {
    const e = fmExt(name);
    if (FM_EXT.image.indexOf(e) >= 0) return 'image';
    if (e === 'pdf') return 'pdf';
    if (e === 'md' || e === 'markdown') return 'md';
    if (e === 'html' || e === 'htm') return 'html';
    if (FM_EXT.video.indexOf(e) >= 0) return 'video';
    if (FM_EXT.audio.indexOf(e) >= 0) return 'audio';
    if (FM_CODE_EXT.indexOf(e) >= 0) return 'code';
    if (['txt', 'csv', 'log', 'tsv'].indexOf(e) >= 0 || !e) return 'text';
    return 'other';
  }
  function highlight(code, ext) {
    let s = esc(code);
    s = s.replace(/(&quot;(?:[^&]|&(?!quot;))*?&quot;|&#39;(?:[^&]|&(?!#39;))*?&#39;|`[^`]*`)/g, '<span class="s">$1</span>');
    s = s.replace(/(^|\n)(\s*(?:#|\/\/)[^\n]*)/g, (m, a, b) => a + '<span class="c">' + b + '</span>');
    s = s.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="n">$1</span>');
    s = s.replace(/\b(function|return|const|let|var|if|else|for|while|import|from|export|class|def|async|await|try|except|finally|raise|with|as|in|not|and|or|None|True|False|null|true|false|select|insert|update|delete|where|create|table)\b/g, '<span class="k">$1</span>');
    return s;
  }
  function mdToHtml(src) {
    const lines = src.replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0, para = [], list = null;
    const inline = t => esc(t)
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<i>$2</i>')
      .replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">🖼 $1</a>')
      .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    const flushP = () => { if (para.length) { out.push('<p>' + inline(para.join(' ')) + '</p>'); para = []; } };
    const flushL = () => { if (list) { out.push('</' + list + '>'); list = null; } };
    while (i < lines.length) {
      const ln = lines[i];
      let m;
      if (/^```/.test(ln)) { flushP(); flushL(); const buf = []; i++; while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]); i++; out.push('<pre><code>' + esc(buf.join('\n')) + '</code></pre>'); continue; }
      if ((m = /^(#{1,6})\s+(.*)$/.exec(ln))) { flushP(); flushL(); out.push('<h' + m[1].length + '>' + inline(m[2]) + '</h' + m[1].length + '>'); i++; continue; }
      if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(ln)) { flushP(); flushL(); out.push('<hr>'); i++; continue; }
      if ((m = /^>\s?(.*)$/.exec(ln))) { flushP(); flushL(); const buf = [m[1]]; i++; while (i < lines.length && /^>/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, '')); out.push('<blockquote>' + inline(buf.join(' ')) + '</blockquote>'); continue; }
      if (/^\|.*\|\s*$/.test(ln) && i + 1 < lines.length && /^\|\s*:?-+/.test(lines[i + 1])) {
        flushP(); flushL();
        const rows = []; while (i < lines.length && /^\|/.test(lines[i])) rows.push(lines[i++]);
        const cells = r => r.replace(/^\||\|\s*$/g, '').split('|').map(c => inline(c.trim()));
        out.push('<table><thead><tr>' + cells(rows[0]).map(c => '<th>' + c + '</th>').join('') + '</tr></thead><tbody>' +
          rows.slice(2).map(r => '<tr>' + cells(r).map(c => '<td>' + c + '</td>').join('') + '</tr>').join('') + '</tbody></table>');
        continue;
      }
      if ((m = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(ln))) {
        flushP();
        const kind = /\d/.test(m[1]) ? 'ol' : 'ul';
        if (list !== kind) { flushL(); out.push('<' + kind + '>'); list = kind; }
        out.push('<li>' + inline(m[2]) + '</li>'); i++; continue;
      }
      if (!ln.trim()) { flushP(); flushL(); i++; continue; }
      para.push(ln.trim()); i++;
    }
    flushP(); flushL();
    return out.join('\n');
  }
  async function fmView(id) {
    const p = S.lib.panels[id]; const it = fmSel(p);
    if (!it || it.type !== 'file') return;
    const rel = fmJoin(p.path, it.name);
    const raw = '/api/files/raw?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(rel);
    const kind = fmKind(it.name);
    const head = '<div class="fm-view-head"><h3>' + esc(it.name) + '</h3><span class="hint-lt num">' + sizeFmt(it.size || 0) + '</span>' +
      '<a class="btn btn-lt btn-sm" href="' + raw + '&download=true" download>' + ico('down', 14, 2) + 'Скачать</a>' +
      '<button class="btn btn-lt btn-sm" data-close="1">' + ico('x', 14, 2.2) + 'Закрыть</button></div>';
    let body = '';
    if (kind === 'image') body = '<img src="' + raw + '" alt="' + esc(it.name) + '">';
    else if (kind === 'pdf') body = '<iframe src="' + raw + '" title="' + esc(it.name) + '"></iframe>';
    else if (kind === 'video') body = '<video controls src="' + raw + '" style="max-width:100%;max-height:70vh;display:block;margin:0 auto"></video>';
    else if (kind === 'audio') body = '<audio controls src="' + raw + '" style="width:100%"></audio>';
    else if (kind === 'other') body = '<div class="fm-empty">Предпросмотра для этого типа нет — скачай файл.</div>';
    else body = '<div class="fm-empty">Читаю…</div>';
    const el = fmModal('', head + '<div class="fm-view-body">' + body + '</div>');
    if (['md', 'html', 'code', 'text'].indexOf(kind) < 0) return;
    try {
      const t = await api('/api/files/text?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(rel));
      const box = el.querySelector('.fm-view-body');
      if (kind === 'md') box.innerHTML = '<div class="fm-md">' + mdToHtml(t.text) + '</div>';
      else if (kind === 'html') { box.innerHTML = '<iframe sandbox="" title="' + esc(it.name) + '"></iframe>'; box.querySelector('iframe').srcdoc = t.text; }
      else box.innerHTML = '<pre class="fm-code">' + (kind === 'code' ? highlight(t.text, fmExt(it.name)) : esc(t.text)) + '</pre>';
    } catch (e) { const box = el.querySelector('.fm-view-body'); if (box) box.innerHTML = '<div class="fm-empty fm-err">' + esc(e.message) + '</div>'; }
  }

  /* ---- редактор текста с версиями ---- */
  async function fmEdit(id) {
    const p = S.lib.panels[id]; const it = fmSel(p);
    if (!it || it.type !== 'file') return;
    const rel = fmJoin(p.path, it.name);
    let t;
    try { t = await api('/api/files/text?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(rel)); }
    catch (e) { toast('Не открылось: ' + e.message, 'no'); return; }
    if (!t.writable) { toast('Корень только для чтения — открой просмотр (F3)', 'no'); return; }
    const versHTML = vs => vs && vs.length
      ? '<div class="fm-vers">' + ico('clock', 13, 2) + 'Версии: ' + vs.map(v => '<button type="button" class="chip" data-fmver="' + esc(v.id) + '" title="' + esc(v.who || '') + '">' + esc(new Date(v.at).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })) + '</button>').join('') + '</div>'
      : '<div class="fm-vers">' + ico('clock', 13, 2) + 'Версий пока нет — первая появится после сохранения</div>';
    const el = fmModal('', '<div class="fm-view-head"><h3>' + esc(it.name) + '</h3><span class="hint-lt">' + esc((fmRoot(p.root) || {}).title || p.root) + '</span>' +
      '<button class="btn btn-primary btn-sm" data-fmsave="1">' + ico('check', 14, 2.2) + 'Сохранить</button>' +
      '<button class="btn btn-lt btn-sm" data-close="1">Отмена</button></div>' +
      '<div class="fm-view-body"><textarea class="fm-edit-ta" id="fmEditTa" aria-label="Содержимое файла ' + esc(it.name) + '" spellcheck="false"></textarea>' + versHTML(t.versions) + '</div>');
    const ta = el.querySelector('#fmEditTa');
    ta.value = t.text; ta.focus();
    el.addEventListener('click', async ev => {
      const v = ev.target.closest('[data-fmver]');
      if (v) {
        try { const r = await api('/api/files/versions?root=' + encodeURIComponent(p.root) + '&path=' + encodeURIComponent(rel) + '&id=' + encodeURIComponent(v.getAttribute('data-fmver'))); ta.value = r.text; toast('Версия подставлена в редактор — сохрани, чтобы вернуть'); }
        catch (e) { toast('Не вышло: ' + e.message, 'no'); }
        return;
      }
      if (!ev.target.closest('[data-fmsave]')) return;
      const btn = ev.target.closest('[data-fmsave]'); btn.disabled = true;
      try {
        const r = await api('/api/files/text', { method: 'PUT', body: JSON.stringify({ root: p.root, path: rel, text: ta.value }) });
        el.querySelector('.fm-vers').outerHTML = versHTML(r.versions);
        btn.disabled = false;
        fmRefresh([id]);
        toast('Сохранено, версий: ' + (r.versions || []).length);
      } catch (e) { btn.disabled = false; toast('Не сохранилось: ' + e.message, 'no'); }
    });
  }

  /* ---- журнал операций ---- */
  async function fmJournal() {
    let items = [];
    try { items = (await api('/api/files/journal?limit=150')).items || []; }
    catch (e) { toast('Журнал не загрузился: ' + e.message, 'no'); return; }
    const when = iso => new Date(iso).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    const rt = r => (fmRoot(r) || {}).title || r || '';
    const rows = items.map(j => '<tr' + (j.ok ? '' : ' style="color:var(--coral-ink)"') + '><td class="num">' + esc(when(j.at)) + '</td><td>' + esc(j.who) + '</td><td>' + esc(j.op) + '</td>' +
      '<td>' + (j.src_root ? esc(rt(j.src_root)) + ' / ' + esc(j.src_path || '') : '') + (j.dst_root ? ' → ' + esc(rt(j.dst_root)) + ' / ' + esc(j.dst_path || '') : '') + '</td>' +
      '<td class="num">' + (j.size_bytes != null ? sizeFmt(j.size_bytes) : '') + '</td><td>' + esc(j.detail || '') + '</td></tr>').join('');
    fmModal('', '<div class="fm-view-head"><h3>Журнал операций с файлами</h3><span class="hint-lt">последние ' + items.length + '</span><button class="btn btn-lt btn-sm" data-close="1">Закрыть</button></div>' +
      '<div class="fm-view-body"><div class="tbl-wrap"><table class="tbl tbl-sm"><thead><tr><th>Когда</th><th>Кто</th><th>Что</th><th>Откуда → куда</th><th>Размер</th><th>Примечание</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="6" class="kempty">Операций ещё не было</td></tr>') + '</tbody></table></div></div>');
  }

  /* ---- события ---- */
  document.addEventListener('change', e => {
    const t = e.target;
    if (!t || !t.getAttribute) return;
    const root = t.getAttribute('data-fmroot'); if (root) { fmGo(root, t.value, ''); return; }
    const srt = t.getAttribute('data-fmsort'); if (srt) { S.lib.panels[srt].sort = t.value; fmSave(); render(); return; }
    if (t.id === 'fmUpload' && t.files && t.files.length) { fmUploadFiles(S.lib.active, t.files); t.value = ''; }
  });
  let FM_Q_TIMER = null;
  document.addEventListener('input', e => {
    const t = e.target;
    const id = t && t.getAttribute && t.getAttribute('data-fmq');
    if (!id) return;
    S.lib.panels[id].q = t.value; S.lib.panels[id].sel = null;
    clearTimeout(FM_Q_TIMER);
    FM_Q_TIMER = setTimeout(() => { const pos = t.selectionStart; render(); const n = document.querySelector('[data-fmq="' + id + '"]'); if (n) { n.focus(); n.setSelectionRange(pos, pos); } }, 180);
  });
  document.addEventListener('click', e => {
    if (S.route !== 'library') return;
    const c = sel => e.target.closest(sel);
    let el;
    if ((el = c('[data-fmbar]'))) { e.preventDefault(); e.stopImmediatePropagation(); fmBarSet(!S.lib.barOpen); return; }
    if ((el = c('[data-fmact]'))) { e.preventDefault(); e.stopImmediatePropagation(); if (!el.disabled) { fmBarSet(false); fmAction(el.getAttribute('data-fmact')); } return; }
    if ((el = c('[data-fmtab]'))) { e.stopImmediatePropagation(); S.lib.active = el.getAttribute('data-fmtab'); fmSave(); render(); return; }
    if ((el = c('[data-fmgo]'))) { e.stopImmediatePropagation(); fmGo(el.getAttribute('data-fmgo'), null, el.getAttribute('data-fmpath')); return; }
    if ((el = c('[data-fmup]'))) { e.stopImmediatePropagation(); fmUp(el.getAttribute('data-fmup')); return; }
    if ((el = c('[data-fmasc]'))) { e.stopImmediatePropagation(); const p = S.lib.panels[el.getAttribute('data-fmasc')]; p.asc = !p.asc; fmSave(); render(); return; }
    if ((el = c('[data-fmhidden]'))) { e.stopImmediatePropagation(); const id = el.getAttribute('data-fmhidden'); const p = S.lib.panels[id]; p.hidden = !p.hidden; p.sel = null; fmSave(); render(); fmLoad(id); return; }
    if ((el = c('[data-fmrefresh]'))) { e.stopImmediatePropagation(); fmRefresh([el.getAttribute('data-fmrefresh')]); return; }
    if ((el = c('[data-fmrefreshall]'))) { e.stopImmediatePropagation(); fmBarSet(false); fmRefresh().then(() => toast('Списки обновлены')); return; }
    if ((el = c('[data-fmbm]'))) {
      e.stopImmediatePropagation();
      const p = S.lib.panels[el.getAttribute('data-fmbm')];
      const i = S.lib.bookmarks.findIndex(b => b.root === p.root && b.path === p.path);
      if (i >= 0) S.lib.bookmarks.splice(i, 1);
      else S.lib.bookmarks.push({ root: p.root, path: p.path, title: ((fmRoot(p.root) || {}).title || p.root) + (p.path ? ' / ' + p.path.split('/').slice(-1)[0] : '') });
      fmSave(); render(); return;
    }
    if ((el = c('[data-fmbmgo]'))) { e.stopImmediatePropagation(); const b = S.lib.bookmarks[+el.getAttribute('data-fmbmi')]; if (b) fmGo(el.getAttribute('data-fmbmgo'), b.root, b.path); return; }
    if ((el = c('[data-fmrow]'))) {
      e.stopImmediatePropagation();
      if (!document.body.contains(el)) return;   /* строка из уже перерисованного списка */
      const id = el.getAttribute('data-fmrow'), i = +el.getAttribute('data-fmi');
      const p = S.lib.panels[id];
      /* На телефоне второе касание по выбранной строке открывает её (dblclick там ненадёжен);
         мышью — только двойной клик или Enter. */
      if (e.pointerType === 'touch' && S.lib.active === id && p.sel === i) { fmOpen(id); return; }
      fmSelect(id, i);
      return;
    }
    if ((el = c('[data-fmpanel]'))) { const id = el.getAttribute('data-fmpanel'); if (S.lib.active !== id) fmSelect(id, S.lib.panels[id].sel); }
  }, true);
  document.addEventListener('dblclick', e => {
    if (S.route !== 'library') return;
    const el = e.target.closest('[data-fmrow]');
    if (!el || !document.body.contains(el)) return;
    e.preventDefault();
    const id = el.getAttribute('data-fmrow');
    S.lib.active = id; S.lib.panels[id].sel = +el.getAttribute('data-fmi');
    fmOpen(id);
  });
  document.addEventListener('keydown', e => {
    if (S.route !== 'library') return;
    if (document.querySelector('.fm-modal, .pick-wrap')) return;
    const tag = (e.target.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select';
    const map = { F3: 'view', F4: 'edit', F5: 'copy', F6: 'move', F7: 'mkdir', F8: 'trash', Delete: 'trash' };
    if (map[e.key] && !(typing && e.key === 'Delete')) { e.preventDefault(); const L = fmList(S.lib.panels[S.lib.active]); if (L && L.trash && map[e.key] === 'trash') return; fmAction(map[e.key]); return; }
    if (typing) return;
    const id = S.lib.active, p = S.lib.panels[id], items = fmItems(p);
    if (e.key === 'Tab') { e.preventDefault(); S.lib.active = fmOther(id); fmSave(); render(); return; }
    if (e.key === 'Enter') { e.preventDefault(); fmOpen(id); return; }
    if (e.key === 'Backspace') { e.preventDefault(); fmUp(id); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const n = items.length; if (!n) return;
      const cur = p.sel == null ? -1 : p.sel;
      p.sel = e.key === 'ArrowDown' ? Math.min(n - 1, cur + 1) : Math.max(0, cur - 1);
      render();
      const row = document.querySelector('[data-fmrow="' + id + '"][data-fmi="' + p.sel + '"]');
      if (row) row.scrollIntoView({ block: 'nearest' });
    }
  });
  /* drag-and-drop загрузка на панель */
  document.addEventListener('dragover', e => { const pnl = e.target.closest && e.target.closest('.fm-panel'); if (pnl) { e.preventDefault(); pnl.setAttribute('data-over', '1'); } });
  document.addEventListener('dragleave', e => { const pnl = e.target.closest && e.target.closest('.fm-panel'); if (pnl && !pnl.contains(e.relatedTarget)) pnl.removeAttribute('data-over'); });
  document.addEventListener('drop', e => {
    const pnl = e.target.closest && e.target.closest('.fm-panel');
    if (!pnl) return;
    e.preventDefault(); pnl.removeAttribute('data-over');
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) fmUploadFiles(pnl.getAttribute('data-fmpanel'), e.dataTransfer.files);
  });

  /* Экран F: очередь материалов от агентов */
  function apprRow(x) {
    const created = new Date(x.created_at);
    const decided = x.decided_at ? new Date(x.decided_at) : null;
    const fmt = d => d.toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    return {
      id: x.id,
      type: x.kind,
      agent: x.agent,
      project_name: x.project_name || null,
      title: x.title,
      preview: '',
      when: fmt(created),
      created_ts: created.getTime(),
      decided_ts: decided ? decided.getTime() : null,
      decided_when: decided ? fmt(decided) : null,
      status: x.status,
      resolution: x.resolution,
      urgent: x.status === 'pending' && (Date.now() - created.getTime() > 86400e3),
      comments: (x.comments || []).map(c => ({
        who: c.author === 'max' ? ((window.APP_CONFIG || {}).owner_name || 'Владелец') : (SPEAK[c.author] || { name: c.author }).name,
        text: c.body
      })),
      file: x.file_id ? {
        id: x.file_id, category: x.file_category, title: x.file_title,
        url: '/api/library/files/' + x.file_id + '/raw',
        size: sizeFmt(x.size_bytes || 0), deleted: x.file_deleted
      } : null
    };
  }

  async function loadApprovals() {
    const r = await api('/api/approvals');
    S.approvals = (r.items || []).map(apprRow);
  }

  async function decideApproval(id, act) {
    const box = document.querySelector('[data-cmtinput="' + id + '"]');
    const comment = box ? box.value.trim() : '';
    try {
      await api('/api/approvals/' + id + '/decision', {
        method: 'POST',
        body: JSON.stringify({ action: act, comment: comment || null })
      });
      delete S.openCmt[id];
      await loadApprovals(); render();
      const t = { approve: ['Утверждено', 'ok'], reject: ['Отклонено', 'no'],
                  revision: ['Отправлено на доработку', 'rev'],
                  reopen: ['Вернул в очередь', ''] }[act] || ['Готово', ''];
      toast(t[0], t[1] || undefined);
    } catch (e2) { toast('Не вышло: ' + e2.message, 'no'); }
  }

  async function sendApprComment(id) {
    const box = document.querySelector('[data-cmtinput="' + id + '"]');
    const txt = box ? box.value.trim() : '';
    if (!txt) { if (box) box.focus(); return; }
    try {
      await api('/api/approvals/' + id + '/comments', {
        method: 'POST', body: JSON.stringify({ body: txt })
      });
      delete S.openCmt[id];
      await loadApprovals(); render();
      toast('Комментарий сохранён');
    } catch (e2) { toast('Не вышло: ' + e2.message, 'no'); }
  }

  async function loadOwners() {
    const r = await api('/api/owners');
    OWNERS = r.items || [];
    /* Состав из owners.yml нужен подписям в чате и панелям календаря
       (ownerTitle). В подвале панели он больше не рисуется: карточка
       владельца и ряд аватарок ни на что не нажимались — убраны 29.08. */
    const me = OWNERS.find(o => o.id === 'max');
    if (me) {
      SPEAK.me = { id: 'me', name: me.title, initials: me.initials, role: 'Владелец', tone: 'ink' };
    }
  }

  async function loadGoals() {
    GOALS = await api('/api/goals');
  }

  /* Задачи текущей недели по узлам — листья ментальной карты (пункт 6).
     Дни тянутся так же, как в календаре; дней без файла честно нет. */
  let MAPTASKS_LOADED = false;

  async function loadMapTasks() {
    if (MAPTASKS_LOADED) return;
    MAPTASKS_LOADED = true;
    try {
      const w = await api('/api/calendar/week');
      const dates = ((w && w.days) || []).map(d => d.date).filter(Boolean);
      const days = await Promise.all(dates.map(dt =>
        api('/api/calendar/day/' + dt).then(d => [dt, d]).catch(() => [dt, null])));
      const byNode = {};
      days.forEach(([dt, d]) => {
        ((d && d.tasks) || []).forEach(t => {
          if (!t.node) return;
          (byNode[t.node] = byNode[t.node] || []).push(Object.assign({ date: dt }, t));
        });
      });
      window.MAPTASKS = byNode;
      if (S.route === 'calendar' && S.calTab === 'map') render();
    } catch (e) {
      MAPTASKS_LOADED = false;   /* следующий заход на карту попробует снова */
      toast('Задачи недели для карты не загрузились: ' + e.message, 'no');
    }
  }

  /* Комбобокс позиции Арчи: фокус открывает ПОЛНЫЙ прокручиваемый список
     с группами по провайдерам и ценами за 1M — текущее значение поля списком
     не фильтрует, оно просто подсвечено. Фильтр включается только когда
     Владелец начал вводить сам (data-dirty). Выбор пункта — PUT. */

  const PROVIDER_ORDER = ['alias', 'anthropic', 'gemini', 'vertex_ai', 'deepseek',
                          'openrouter', 'minimax', 'elevenlabs', 'nvidia_nim'];
  const PROVIDER_TITLES = {
    alias: 'Алиасы шлюза — config.yaml',
    anthropic: 'Anthropic — напрямую',
    gemini: 'Google — AI Studio',
    vertex_ai: 'Google — Vertex (кредиты GCP)',
    deepseek: 'DeepSeek — напрямую',
    openrouter: 'OpenRouter — посредник',
    minimax: 'MiniMax — напрямую',
    elevenlabs: 'ElevenLabs — звук',
    nvidia_nim: 'NVIDIA NIM'
  };

  function priceLine(m) {
    if (m.free) return 'бесплатно';
    const f = v => v >= 0.01 ? v.toFixed(2) : Number(v.toPrecision(2)).toString();
    if (m.in_per_m == null && m.out_per_m == null) return 'цена не задана';
    return '$' + (m.in_per_m == null ? '?' : f(m.in_per_m)) + ' вход · $' +
           (m.out_per_m == null ? '?' : f(m.out_per_m)) + ' выход за 1M';
  }

  function mcOptHTML(pos, m, current) {
    const bits = [priceLine(m)];
    if (m.resolves_to) bits.push('= ' + m.resolves_to);
    const sel = m.id === current;
    return '<button type="button" class="mc-opt" data-mcpick="' + esc(pos) + '" ' +
        'data-mid="' + esc(m.id) + '" aria-selected="' + sel + '">' +
      '<b class="num">' + esc(m.id) + (sel ? ' ✓' : '') + '</b>' +
      '<span>' + esc(bits.join(' · ')) + '</span>' +
    '</button>';
  }

  function posRow(pos) {
    return ((window.ARCHIE && window.ARCHIE.items) || []).find(r => r.position === pos) || null;
  }

  function renderMcList(pos) {
    const box = document.querySelector('[data-mclist="' + pos + '"]');
    const inp = document.querySelector('[data-mcinput="' + pos + '"]');
    if (!box || !inp) return;
    const all = ((window.ARCHIE && window.ARCHIE.gateway) || {})[pos] || [];
    if (!all.length) {
      box.innerHTML = '<div class="mc-opt-note">' +
        (window.ARCHIE && window.ARCHIE.gateway_error
          ? 'Каталог /model/info недоступен — выбирать не из чего.'
          : 'В /model/info нет моделей этой модальности.') + '</div>';
      box.hidden = false;
      return;
    }
    const q = inp.dataset.dirty === '1' ? inp.value.trim().toLowerCase() : '';
    const current = (posRow(pos) || {}).value;
    const hit = all.filter(m =>
      !q || m.id.toLowerCase().indexOf(q) >= 0 ||
      (m.resolves_to || '').toLowerCase().indexOf(q) >= 0);
    /* Группы: алиасы шлюза первыми, дальше провайдеры в заданном порядке */
    const groups = {};
    hit.forEach(m => {
      const key = m.resolves_to ? 'alias'
        : (m.id.indexOf('/') > 0 ? m.id.slice(0, m.id.indexOf('/')) : 'прочее');
      (groups[key] = groups[key] || []).push(m);
    });
    const order = PROVIDER_ORDER.filter(k => groups[k])
      .concat(Object.keys(groups).filter(k => PROVIDER_ORDER.indexOf(k) < 0).sort());
    box.innerHTML = order.map(k =>
      '<div class="mc-group-head">' + esc(PROVIDER_TITLES[k] || k) +
        ' <i>' + groups[k].length + '</i></div>' +
      groups[k].map(m => mcOptHTML(pos, m, current)).join('')
    ).join('') +
      (!hit.length
        ? '<div class="mc-opt-note">Ничего не найдено по «' + esc(inp.value.trim()) + '». ' +
          'Ищи по кусочку ID: «opus», «gemini», «deepseek»…</div>'
        : '');
    box.hidden = false;
    inp.setAttribute('aria-expanded', 'true');
    const sel = box.querySelector('[aria-selected="true"]');
    if (sel && !q) sel.scrollIntoView({ block: 'center' });
  }

  function closeMcLists() {
    document.querySelectorAll('.mc-list').forEach(b => { b.hidden = true; });
    document.querySelectorAll('[data-mcinput]').forEach(i =>
      i.setAttribute('aria-expanded', 'false'));
  }

  function resetMcInput(pos) {
    const inp = document.querySelector('[data-mcinput="' + pos + '"]');
    const cur = (posRow(pos) || {}).value;
    if (inp) { inp.value = cur || ''; inp.dataset.dirty = ''; }
  }

  /* PUT позиции: значение и/или переключатель; ответ — свежая строка */
  async function putPosition(pos, body, okText) {
    const row = await api('/api/archie/models/' + pos, { method: 'PUT', body: JSON.stringify(body) });
    const items = (window.ARCHIE && window.ARCHIE.items) || [];
    const i = items.findIndex(r => r.position === pos);
    if (i >= 0) items[i] = row;
    /* маршрут Арчи (чип в композере, подпись карточки) считает сервер */
    try { window.ARCHIE.route = (await api('/api/archie/models')).route; } catch (e) { /* чип обновится позже */ }
    render();
    toast(okText(row));
    return row;
  }

  async function pickMcModel(pos, modelId) {
    const inp = document.querySelector('[data-mcinput="' + pos + '"]');
    if (inp) inp.disabled = true;
    try {
      await putPosition(pos, { value: modelId },
        r => POS_TITLES[pos] + ' → ' + r.value + ', версия ' + r.version);
    } catch (err) {
      if (inp) inp.disabled = false;
      resetMcInput(pos);
      closeMcLists();
      toast('Не вышло: ' + err.message, 'no');
    }
  }

  // ------------------------------------------------------------------ ветки

  function threadRow(t) {
    const isArchie = t.agent === 'orchestrator';
    return {
      id: t.id,
      agent: t.agent,
      kind: t.kind,
      participants: t.participants || [],
      project: t.project_name || null,
      projectId: t.project_id || null,
      title: t.project_name || t.agent_title || t.title,
      mode: t.mode || null,
      connected: t.connected,
      updated: hhmm(t.last_message_at || t.created_at),
      preview: t.preview || 'Пока пусто',
      tag: t.project_name ? 'Проект'
           : (t.connected ? (isArchie ? 'Арчи' : t.agent_title) : 'не подключён'),
      messages: []
    };
  }

  async function loadThreads(keepOpen) {
    const r = await api('/api/chats');
    DATA.chats = (r.items || []).map(threadRow);
    S.chats = DATA.chats;
    const wanted = keepOpen || S.chatId;
    S.chatId = DATA.chats.some(c => c.id === wanted) ? wanted : r.latest;
    return r;
  }

  async function loadMessages(chatId) {
    const ch = DATA.chats.find(c => c.id === chatId);
    if (!ch) return;
    const r = await api('/api/chats/' + chatId + '/messages');
    const items = r.items || [];
    ch.messages = items.map((m, i) => {
      /* Прерванный или упавший обмен — честный пузырь с причиной; последний
         можно повторить кнопкой (дельта 5: тот же вопрос, тот же пузырь). */
      const broken = m.role === 'assistant' &&
        (m.status === 'interrupted' || m.status === 'error');
      const text = broken
        ? ['<span class="msg-broken">' + ico('rotate', 14, 2) + ' ' +
           esc(m.error || 'обмен прерван') + '</span>' +
           (i === items.length - 1
             ? '<button class="btn btn-sm btn-lt" style="margin-top:8px" data-retry="1">Повторить</button>'
             : '')]
        : [esc(m.body).replace(/\n/g, '<br>')];
      return {
        /* Кто отвечал — из журнала вызова: после смены собеседника старые
           ответы остаются подписаны тем, кто их дал */
        who: m.role === 'user' ? 'me' : (m.caller || ch.agent),
        time: hhmm(m.created_at),
        text: text,
        files: (m.files || []).map(f => ({
          id: f.id, title: f.title, category: f.category,
          size: f.size_human, url: f.url, deleted: f.deleted
        }))
      };
    });
  }

  // ------------------------------------------- новая ветка: агент или проект

  /* «Новый чат» (пункт 2, 28.08): выбор собеседника — агент, в проекте или
     вне проекта. Модель в ветке не выбирается (07.09.2026). */
  function openAgentPicker() {
    if (document.getElementById('agentPicker')) return;
    const projOpts = ['<option value="">— вне проекта —</option>'].concat(
      PROJECTS.map(p =>
        '<option value="' + esc(p.id) + '">' + esc(p.name) + '</option>')).join('');

    const groups = (window.AGENT_GROUPS || []).filter(g => g.items.length);
    const rowOf = a =>
      '<button class="pick-row" data-agent="' + esc(a.id) + '" ' +
        (a.connected ? '' : 'data-off="1"') + '>' +
        agentAvHTML(a, '') +
        '<span class="pick-txt"><b>' + esc(a.title) + '</b>' +
          '<span>' + esc(a.connected ? a.note : (a.why || a.note)) + '</span></span>' +
      '</button>';
    const agentRows = groups.length
      ? groups.map(g => '<div class="pick-head" style="margin-top:6px">' + esc(g.title) + '</div>' +
          g.items.map(id => byId(AGENTS, id)).filter(Boolean).map(rowOf).join('')).join('')
      : AGENTS.map(rowOf).join('');

    const el = document.createElement('div');
    el.id = 'agentPicker';
    el.innerHTML =
      '<div class="pick-card" role="dialog" aria-label="Новый чат">' +
        '<h3>Новый чат</h3>' +
        '<label class="pick-model"><span>Где</span>' +
          '<select id="pickProject" class="input" aria-label="Проект или вне проекта">' +
            projOpts + '</select></label>' +
        '<div class="pick-head">С кем</div>' +
        '<div class="pick-list">' + agentRows + '</div>' +
        '<button class="btn btn-lt btn-block" data-cancel="1">Отмена</button>' +
      '</div>';
    document.body.appendChild(el);

    el.addEventListener('click', async ev => {
      if (ev.target === el || ev.target.closest('[data-cancel]')) { el.remove(); return; }
      const row = ev.target.closest('[data-agent]');
      if (!row) return;
      const body = {
        agent: row.getAttribute('data-agent'),
        project: document.getElementById('pickProject').value || null
      };
      el.remove();
      try {
        const made = await api('/api/chats', { method: 'POST', body: JSON.stringify(body) });
        PENDING = [];
        await loadThreads(made.id);
        await loadMessages(S.chatId);
        go('chat', { focusComposer: true });
        toast('Ветка создана');
      } catch (e) { toast('Не вышло: ' + e.message); }
    });
  }

  /* Экран «Мои агенты»: клик по карточке — в последнюю ветку с агентом */
  async function openAgentThread(agentId) {
    const existing = DATA.chats.find(c => c.agent === agentId && !c.projectId);
    if (existing) {
      S.chatId = existing.id; PENDING = [];
      loadMessages(existing.id).then(() => go('chat')).catch(() => go('chat'));
      return;
    }
    try {
      const made = await api('/api/chats', {
        method: 'POST', body: JSON.stringify({ agent: agentId })
      });
      PENDING = [];
      await loadThreads(made.id);
      await loadMessages(S.chatId);
      go('chat', { focusComposer: true });
      toast('Ветка создана');
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
  }

  /* Сцена игрового режима (office.js) живёт вне живого слоя и зовёт действия через
     window: клик по столу и по чипу должен открывать ту же живую ветку, что карточка
     агента. Перехват по [data-agent] их не ловит — у стола и чипа такого атрибута нет. */
  window.LIVE_OPEN_AGENT = openAgentThread;

  /* Экран «Проекты»: вход в проект — его последняя ветка или новая */
  async function openProjectThread(projectId) {
    const existing = DATA.chats.find(c => c.projectId === projectId);
    if (existing) {
      S.chatId = existing.id; PENDING = [];
      loadMessages(existing.id).then(() => go('chat')).catch(() => go('chat'));
      return;
    }
    try {
      const made = await api('/api/chats', {
        method: 'POST', body: JSON.stringify({ project: projectId })
      });
      PENDING = [];
      await loadThreads(made.id);
      await loadMessages(S.chatId);
      go('chat', { focusComposer: true });
      toast('Ветка проекта создана');
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
  }

  // --------------------------------------------------------------- вложения

  function renderAttach() {
    const row = document.getElementById('attachRow');
    if (!row) return;
    row.hidden = PENDING.length === 0;
    row.innerHTML = PENDING.map((f, i) =>
      '<span class="attach-chip" data-busy="' + (f.pending ? 1 : 0) + '">' +
        ico(catIco(f.category || 'doc'), 15) +
        '<b>' + esc(f.title) + '</b>' +
        '<span class="num">' + esc(f.pending ? 'загружается…' : (f.size_human || '')) + '</span>' +
        '<button type="button" data-unattach="' + i + '" ' +
          'title="Убрать" aria-label="Убрать вложение">' + ico('x', 13, 2.2) + '</button>' +
      '</span>').join('');
  }

  async function pickFiles(files) {
    const ch = DATA.chats.find(c => c.id === S.chatId);
    if (!ch) { toast('Сначала выбери ветку'); return; }
    for (const file of Array.from(files)) {
      const stub = { title: file.name, category: 'doc', pending: true };
      PENDING.push(stub);
      renderAttach();
      try {
        const card = await upload(file, ch.id);
        Object.assign(stub, card, { pending: false });
        toast('В библиотеке: ' + card.title);
      } catch (e) {
        PENDING.splice(PENDING.indexOf(stub), 1);
        toast('Не загрузилось: ' + e.message);
      }
      renderAttach();
    }
  }

  // ------------------------------------------------------------- отправка

  function liveSend() {
    const ta = document.getElementById('composerInput');
    const text = ta.value.trim();
    const ready = PENDING.filter(f => !f.pending && f.id);
    if (!text && !ready.length) return;
    if (PENDING.some(f => f.pending)) { toast('Файл ещё загружается'); return; }
    const ch = DATA.chats.find(c => c.id === S.chatId);
    if (!ch) return;
    const body = document.getElementById('threadBody');
    const now = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    const fileIds = ready.map(f => f.id);

    const mine = {
      who: 'me', time: now, text: [esc(text).replace(/\n/g, '<br>')],
      files: ready.map(f => ({ id: f.id, title: f.title, category: f.category,
                               size: f.size_human, url: f.url }))
    };
    ch.messages.push(mine);
    ch.preview = text || (ready[0] && ready[0].title) || 'файл';
    ch.updated = now;
    body.insertAdjacentHTML('beforeend', msgHTML(mine, true));
    ta.value = ''; ta.style.height = 'auto';
    PENDING = []; renderAttach();
    document.getElementById('sendBtn').setAttribute('data-empty', '1');
    body.scrollTop = body.scrollHeight;
    renderChatList();

    const sp = speakerOf(ch.agent);
    body.insertAdjacentHTML('beforeend',
      '<div class="msg msg-agent msg-new" id="typingRow">' + avHTML(sp) +
      '<div class="msg-b"><div class="msg-meta"><span class="msg-who">' + esc(sp.name) + '</span>' +
      '<span class="msg-time">думает…</span></div>' +
      '<div class="bub"><span class="typing"><i></i><i></i><i></i></span></div></div></div>');
    body.scrollTop = body.scrollHeight;

    /* Модель не передаётся: у Арчи — позиции его карточки, у остальных — профиль */
    const payload = { text: text || '(файл без текста)', file_ids: fileIds };
    api('/api/chats/' + ch.id + '/messages', {
      method: 'POST',
      body: JSON.stringify(payload)
    }).then(res => {
      const row = document.getElementById('typingRow');
      if (row) row.remove();
      const note = res.fallback_reason
        ? ' <span class="hint-lt">(ответил запасной путь: ' + esc(res.fallback_reason) + ')</span>' : '';
      const reply = { who: ch.agent, time: now,
                      text: [esc(res.body).replace(/\n/g, '<br>') + note] };
      ch.messages.push(reply);
      ch.preview = res.body.slice(0, 90);
      body.insertAdjacentHTML('beforeend', msgHTML(reply, true));
      /* Конференция v1: ответы участников приходят тем же ответом, по очереди */
      (res.conference || []).forEach(p => {
        const rep = { who: p.agent, time: now,
                      text: [p.error
                        ? '<span class="msg-broken">' + esc(p.error) + '</span>'
                        : esc(p.body || '').replace(/\n/g, '<br>')] };
        ch.messages.push(rep);
        body.insertAdjacentHTML('beforeend', msgHTML(rep, true));
      });
      body.scrollTop = body.scrollHeight;
      renderChatList();
    }).catch(err => {
      const row = document.getElementById('typingRow');
      if (row) row.remove();
      // 501 — «агент ещё не подключён». Это не поломка, а честное состояние.
      const cls = err.status === 501 ? 'bub-warn' : 'bub-err';
      body.insertAdjacentHTML('beforeend',
        '<div class="msg msg-note"><div class="bub ' + cls + '">' + esc(err.message) + '</div></div>');
      body.scrollTop = body.scrollHeight;
    });
  }

  // ---------------------------------------------------------------- календарь
  /* FullCalendar (vendor/fullcalendar, локально) поверх calendar/: неделя и
     день. На видимый диапазон тянутся /api/calendar/day/{дата}; дни, которых
     в calendar/ нет, честно пропускаются — сетка остаётся пустой. Чек-бокс на
     задаче и перенос уходят коммитом через /api/calendar/report|move. */

  let FC = null;         /* живой экземпляр FullCalendar */
  let FC_READY = false;  /* оба файла vendor/fullcalendar загружены и выполнены */
  let FC_WAIT = false;   /* загрузка идёт — повторные отрисовки её не дублируют */

  /* FullCalendar (283 КБ) подгружается при первом открытии календаря, а не на старте
     приложения (аудит UI №6, 23.11.2026): остальным экранам он не нужен. Воркер держит оба
     файла в кэше оболочки, так что со второго раза — без сети. Сорвалась загрузка — запись
     о скрипте убирается, и следующее открытие раздела пробует заново. */
  const SCRIPTS = {};
  function addScript(src) {
    if (!SCRIPTS[src]) SCRIPTS[src] = new Promise((ok, fail) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = () => ok();
      s.onerror = () => { s.remove(); delete SCRIPTS[src]; fail(new Error('не загрузился ' + src)); };
      document.head.appendChild(s);
    });
    return SCRIPTS[src];
  }
  /* Локаль ru регистрируется в уже загруженном FullCalendar — строго после него. */
  const loadFullCalendar = () => addScript('vendor/fullcalendar/index.global.min.js')
    .then(() => addScript('vendor/fullcalendar/ru.global.min.js'));
  let TASKS = {};        /* id задачи → задача из cal (панель, отчёт) */
  let DAY_META = {};     /* дата → шапка дня: тема, часы, выходной */
  let WEEK_INFO = null;  /* текущая неделя из cal week: тема, чекпоинт */
  let RANGE_DATES = [];  /* даты видимого диапазона */

  function parseSpan(time) {
    if (!time) return null;
    const m = String(time).replace(/[–—]/g, '-').match(/(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})/);
    if (!m) return null;
    const a = +m[1] + (+m[2]) / 60, b = +m[3] + (+m[4]) / 60;
    return { start: a, dur: Math.max(0.25, b - a) };
  }

  function typeOf(t) {
    if (t.status === 'done') return 'pub';
    if (t.priority === 'P0') return 'dead';
    if (t.group === 'secondary') return 'meet';
    return 'task';
  }

  const pad2 = n => (n < 10 ? '0' : '') + n;
  const isoDate = d => d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  const hourISO = h => pad2(Math.min(23, Math.floor(h))) + ':' +
                       (h >= 24 ? '59' : pad2(Math.round((h % 1) * 60))) + ':00';

  function datesBetween(start, end) {  /* [start, end) */
    const out = [], d = new Date(start.getFullYear(), start.getMonth(), start.getDate());
    while (d < end) { out.push(isoDate(d)); d.setDate(d.getDate() + 1); }
    return out;
  }

  function ownerTitle(id) {
    const o = OWNERS.find(x => x.id === id);
    return o ? o.title : (id || '—');
  }

  async function fetchCalRange(start, end) {
    const dates = datesBetween(start, end);
    const days = await Promise.all(dates.map(dt =>
      api('/api/calendar/day/' + dt).then(d => [dt, d]).catch(() => [dt, null])));
    TASKS = {}; DAY_META = {}; RANGE_DATES = dates;
    const events = [], mirror = [];
    days.forEach(([dt, d]) => {
      if (!d) return;
      if (d.day) DAY_META[dt] = d.day;
      (d.tasks || []).forEach(t => {
        TASKS[t.id] = Object.assign({ date: dt }, t);
        const span = parseSpan(t.time);
        const ev = {
          id: t.id, title: t.task,
          classNames: ['fc-ev', 'fc-ev-' + typeOf(t)]
            .concat(t.status === 'done' ? ['fc-ev-done'] : [])
        };
        if (span) {
          ev.start = dt + 'T' + hourISO(span.start);
          ev.end = dt + 'T' + hourISO(span.start + span.dur);
        } else { ev.start = dt; ev.allDay = true; }
        events.push(ev);
        mirror.push({ id: 'ev-' + t.id, taskId: t.id, node: t.node || null, live: true });
      });
    });
    DATA.events = mirror;  /* карта целей находит задачи узла через это */
    fitSlotRange();
    return events;
  }

  /* Часовая шкала — по реальным задачам: час запаса сверху и снизу,
     чтобы сетка не начиналась пустыней с раннего утра. */
  function fitSlotRange() {
    if (!FC) return;
    let lo = 24, hi = 0;
    Object.values(TASKS).forEach(t => {
      const s = parseSpan(t.time);
      if (!s) return;
      lo = Math.min(lo, s.start);
      hi = Math.max(hi, s.start + s.dur);
    });
    if (lo >= hi) { lo = 8, hi = 23; }  /* задач со временем нет — обычный день */
    const min = pad2(Math.max(0, Math.floor(lo) - 1)) + ':00:00';
    const max = pad2(Math.min(24, Math.ceil(hi) + 1)) + ':00:00';
    if (FC.getOption('slotMinTime') !== min) FC.setOption('slotMinTime', min);
    if (FC.getOption('slotMaxTime') !== max) FC.setOption('slotMaxTime', max);
  }

  function evContent(arg) {
    const t = TASKS[arg.event.id];
    const row = document.createElement('div');
    row.className = 'fc-ev-row';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'fc-ev-check';
    cb.checked = !!t && t.status === 'done';
    cb.setAttribute('aria-label', 'Сделано — коммит в calendar/');
    cb.addEventListener('click', ev => { ev.stopPropagation(); toggleDone(arg.event.id, cb); });
    const body = document.createElement('div');
    body.className = 'fc-ev-body';
    const title = document.createElement('span');
    title.className = 'fc-ev-title';
    title.textContent = arg.event.title;
    body.appendChild(title);
    if (arg.timeText) {
      const tm = document.createElement('span');
      tm.className = 'fc-ev-time';
      tm.textContent = arg.timeText;
      body.appendChild(tm);
    }
    row.appendChild(cb); row.appendChild(body);
    return { domNodes: [row] };
  }

  async function toggleDone(taskId, cb) {
    const t = TASKS[taskId];
    if (!t) return;
    const was = t.status === 'done';
    if (cb) cb.disabled = true;
    try {
      await api('/api/calendar/report', {
        method: 'POST',
        body: JSON.stringify({ task_id: taskId, status: was ? 'planned' : 'done' })
      });
      toast(was ? 'Отметка снята — коммит в calendar/' : 'Сделано — коммит в calendar/');
      if (FC) FC.refetchEvents();
    } catch (e) {
      if (cb) { cb.disabled = false; cb.checked = was; }
      toast('Не вышло: ' + e.message, 'no');
    }
  }

  async function moveTask(taskId) {
    const t = TASKS[taskId];
    if (!t) return;
    const to = prompt('Перенести «' + t.task.slice(0, 60) + '» на дату (ГГГГ-ММ-ДД):', t.date);
    if (!to) return;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(to)) { toast('Дата в формате ГГГГ-ММ-ДД', 'no'); return; }
    try {
      await api('/api/calendar/move', {
        method: 'POST',
        body: JSON.stringify({ task_id: taskId, to: to, reason: 'перенесено в приложении' })
      });
      toast('Перенесено на ' + to + ' — коммит в calendar/');
      S.eventId = null;
      if (FC) FC.refetchEvents();
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
  }

  function selTask() {
    const tid = S.eventId ? String(S.eventId).replace(/^ev-/, '') : null;
    return tid && TASKS[tid] ? TASKS[tid] : null;
  }

  function ruDate(dt) {
    return new Date(dt + 'T00:00:00').toLocaleDateString('ru-RU',
      { weekday: 'long', day: 'numeric', month: 'long' });
  }

  function taskSideHTML(t) {
    const type = typeOf(t);
    const badge = type === 'task' ? 'badge-mint' : type === 'meet' ? 'badge-gold'
      : type === 'dead' ? 'badge-coral' : 'badge-mute';
    const nt = nodeTitle(t.node);
    const br = branchOf(t.node);
    const row = (k, v) => v
      ? '<div class="side-row"><span class="k">' + k + '</span><span class="v">' + v + '</span></div>' : '';
    return '<div style="display:flex;align-items:center;gap:8px;margin-bottom:10px">' +
        '<span class="badge ' + badge + '"><i></i>' + EV_TYPES[type].name + '</span>' +
        (t.priority ? '<span class="badge badge-mute"><i></i>' + esc(t.priority) + '</span>' : '') +
        '<button class="ic-lt" style="margin-left:auto" data-ev-close="1" aria-label="Закрыть">' + ico('x', 16, 2.2) + '</button>' +
      '</div>' +
      '<h3>' + esc(t.task) + '</h3>' +
      '<div style="margin-top:8px">' +
      row('Когда', '<span class="num">' + esc(ruDate(t.date)) + (t.time ? ', ' + esc(t.time) : ' — без часа') + '</span>') +
      row('Часы', t.hours ? '<span class="num">' + esc(String(t.hours)) + ' ч</span>' : '') +
      row('Владелец', esc(ownerTitle(t.owner)) +
        (t.with && t.with.length ? ' <span class="hint-lt">+ ' + esc(t.with.map(ownerTitle).join(', ')) + '</span>' : '')) +
      row('Статус', t.status === 'done' ? 'сделано' : esc(t.status || 'в плане')) +
      (nt ? row('Ведёт к цели',
        '<span class="hint-lt" style="display:block;margin-bottom:4px">' + esc(br.title) + '</span>' +
        '<button class="link-node" data-node="' + esc(t.node) + '">' + ico('link', 13, 2) + esc(nt) + '</button>') : '') +
      row('Готово, когда', t.done_when ? '<span class="hint-lt">' + esc(t.done_when) + '</span>' : '') +
      row('Принимает', t.accept ? esc(ownerTitle(t.accept)) : '') +
      row('Факт', t.fact ? '<span class="hint-lt">' + esc(String(t.fact)) + '</span>' : '') +
      '</div>' +
      '<div style="display:flex;gap:7px;margin-top:14px;flex-wrap:wrap">' +
        '<button class="btn btn-sm btn-primary" data-act="ev-done">' + ico('check', 14, 2.2) +
          (t.status === 'done' ? 'Вернуть в план' : 'Отметить сделанным') + '</button>' +
        '<button class="btn btn-sm btn-lt" data-act="ev-move">Перенести</button>' +
      '</div>';
  }

  function rangeSideHTML() {
    const tasks = Object.values(TASKS);
    const planned = RANGE_DATES.filter(dt => DAY_META[dt]);
    if (!planned.length) {
      return '<h3>Эти даты</h3>' +
        '<div class="kempty" style="margin-top:10px">На видимые даты дней в calendar/ нет.</div>';
    }
    const done = tasks.filter(t => t.status === 'done').length;
    const hours = planned.reduce((s, dt) => s + (+DAY_META[dt].hours_planned || 0), 0);
    const offs = planned.filter(dt => DAY_META[dt].day_off);
    /* Разбивка по типам — как в макете, но из настоящих задач диапазона */
    const byType = ['task', 'meet', 'dead', 'pub'].map(k => {
      const n = tasks.filter(t => typeOf(t) === k).length;
      const badge = k === 'task' ? 'badge-mint' : k === 'meet' ? 'badge-gold'
        : k === 'dead' ? 'badge-coral' : 'badge-mute';
      return '<div class="side-row"><span class="k"><span class="badge ' + badge + '"><i></i>' +
        EV_TYPES[k].name + '</span></span><span class="v num">' + n + '</span></div>';
    }).join('');
    let html = '<h3>На виду</h3><div style="margin-top:8px">' + byType +
      '<div class="side-row"><span class="k">Дней в плане</span><span class="v num">' + planned.length + '</span></div>' +
      '<div class="side-row"><span class="k">Задач</span><span class="v num">' + tasks.length +
        (tasks.length ? ' · сделано ' + done : '') + '</span></div>' +
      '<div class="side-row"><span class="k">Часов в плане</span><span class="v num">' +
        (Math.round(hours * 10) / 10) + '</span></div>' +
      (offs.length ? '<div class="side-row"><span class="k">Выходные</span><span class="v num">' +
        offs.map(dt => dt.slice(8, 10) + '.' + dt.slice(5, 7)).join(', ') + '</span></div>' : '') +
      '</div>';
    const w = WEEK_INFO;
    if (w && w.days && w.days.some(dt => RANGE_DATES.indexOf(dt) >= 0)) {
      html += '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line-lt)">' +
        '<div class="sec-title" style="color:var(--ink-3)">' + esc(w.id + ' · ' + (w.title || '')) + '</div>' +
        (w.theme ? '<div class="hint-lt" style="margin-top:6px;line-height:1.5">' + esc(w.theme) + '</div>' : '') +
        (w.checkpoint && w.checkpoint.date
          ? '<div class="hint-lt" style="margin-top:6px">Чекпоинт — ' + esc(w.checkpoint.date) + '</div>' : '') +
        '</div>';
    }
    html += '<div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line-lt)">' +
      '<div class="hint-lt" style="line-height:1.55">Нажми на задачу — покажу детали. Чек-бокс и перенос сразу уходят коммитом в calendar/.</div>' +
      '<button class="btn btn-sm btn-lt" style="margin-top:11px" data-tab="map">' + ico('mindmap', 14, 1.8) + 'Открыть карту целей</button>' +
      '</div>';
    return html;
  }

  function renderCalSide() {
    const box = document.getElementById('calSide');
    if (!box) return;
    const t = selTask();
    box.innerHTML = t ? taskSideHTML(t) : rangeSideHTML();
  }

  window.calMounted = function () {
    const host = document.getElementById('fcHost');
    if (!host) return;
    if (!FC_READY) {
      host.innerHTML = '<div class="kempty">Календарь загружается…</div>';
      if (FC_WAIT) return;
      FC_WAIT = true;
      loadFullCalendar()
        .then(() => { FC_READY = true; FC_WAIT = false; window.calMounted(); })
        .catch(err => {
          FC_WAIT = false;
          /* пока грузилось, могли перерисовать экран — пишем в то, что на нём сейчас */
          const msg = '<div class="kempty">Календарь не загрузился (' + esc(err.message) +
                      '). Проверь связь и открой раздел ещё раз.</div>';
          const h = document.getElementById('fcHost'), side = document.getElementById('calSide');
          if (h) h.innerHTML = msg;
          if (side) side.innerHTML = msg;
        });
      return;
    }
    if (FC) { try { FC.destroy(); } catch (e) { /* пусть */ } FC = null; }
    host.innerHTML = '';   /* убрать «загружается…» перед отрисовкой сетки */
    const phone = window.matchMedia('(max-width: 860px)').matches;
    const sel = selTask();
    FC = new FullCalendar.Calendar(host, {
      locale: 'ru',
      firstDay: 1,
      initialView: S.calView || (phone ? 'timeGridDay' : 'timeGridWeek'),
      initialDate: (sel && sel.date) || S.calDate || undefined,
      headerToolbar: { left: 'prev,today,next', center: phone ? '' : 'title', right: 'timeGridWeek,timeGridDay' },
      buttonText: { today: 'Сегодня', week: 'Неделя', day: 'День' },
      height: 'auto',
      expandRows: true,
      nowIndicator: true,
      slotMinTime: '07:00:00',
      slotMaxTime: '24:00:00',
      scrollTime: '14:00:00',
      allDaySlot: true,
      allDayText: 'без часа',
      dayHeaderFormat: { weekday: 'short', day: 'numeric' },
      slotLabelFormat: { hour: '2-digit', minute: '2-digit', hour12: false },
      eventTimeFormat: { hour: '2-digit', minute: '2-digit', hour12: false },
      events: (info, ok, fail) => {
        fetchCalRange(info.start, info.end)
          .then(evs => { ok(evs); renderCalSide(); })
          .catch(err => { fail(err); toast('Календарь не загрузился: ' + err.message, 'no'); });
      },
      datesSet: info => { S.calView = info.view.type; S.calDate = isoDate(info.view.currentStart); },
      eventContent: evContent,
      eventClick: info => {
        if (info.jsEvent) info.jsEvent.preventDefault();
        S.eventId = 'ev-' + info.event.id;
        document.querySelectorAll('.fc-ev[data-sel]').forEach(el => el.removeAttribute('data-sel'));
        info.el.setAttribute('data-sel', '1');
        renderCalSide();
      },
      eventDidMount: info => {
        if (S.eventId === 'ev-' + info.event.id) info.el.setAttribute('data-sel', '1');
        info.el.title = info.event.title;
      }
    });
    FC.render();
    renderCalSide();
    if (!WEEK_INFO) {
      api('/api/calendar/week')
        .then(w => { WEEK_INFO = w.week || null; renderCalSide(); })
        .catch(() => { /* недели может не быть — панель обойдётся днями */ });
    }
  };

  // ------------------------------------------------------------- перехваты

  document.addEventListener('click', function (e) {
    if (!e.target.closest) return;

    const nb = e.target.closest('#newChat, #newChatTop, [data-newchat]');
    if (nb) { e.preventDefault(); e.stopImmediatePropagation(); openAgentPicker(); return; }

    /* Карточка агента: последняя живая ветка с ним, иначе новая через API.
       Прототипный openEntityChat выдумывал ветку — живому слою так нельзя.
       Строки выбора собеседника в диалоге «+» не трогаем: у него свой код. */
    const ag = e.target.closest('[data-agent]');
    if (ag && !ag.closest('#agentPicker')) {
      e.preventDefault(); e.stopImmediatePropagation();
      openAgentThread(ag.getAttribute('data-agent'));
      return;
    }

    /* Карточка проекта: последняя живая ветка проекта, иначе новая через API */
    /* «N файлов» на карточке проекта — папка проекта в Библиотеке, не ветка (Б3) */
    const of = e.target.closest('[data-openfolder]');
    if (of) { e.preventDefault(); e.stopImmediatePropagation(); go('library', { fm: { panel: 'L', root: 'canon', path: of.getAttribute('data-openfolder').split(' · ')[0] } }); return; }
    const pj = e.target.closest('[data-project]');
    if (pj && !pj.closest('#agentPicker')) {
      e.preventDefault(); e.stopImmediatePropagation();
      openProjectThread(pj.getAttribute('data-project'));
      return;
    }

    /* «Обновить из канона» — pull клона и пересборка карточек */
    const cr = e.target.closest('[data-act="canon-refresh"]');
    if (cr) {
      e.preventDefault(); e.stopImmediatePropagation();
      canonRefresh(cr);
      return;
    }

    /* Позиции моделей Арчи (только в его карточке) */
    const pr = e.target.closest('[data-primary]');
    if (pr) {
      e.preventDefault(); e.stopImmediatePropagation();
      const id = pr.getAttribute('data-primary');
      if ((posRow('primary') || {}).value === id) return;
      putPosition('primary', { value: id }, r => 'Основная: Claude Code · ' + r.value + ', версия ' + r.version)
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }
    const sw = e.target.closest('[data-altswitch]');
    if (sw) {
      e.preventDefault(); e.stopImmediatePropagation();
      const r = posRow('alt') || {};
      putPosition('alt', { value: r.value || null, enabled: !r.enabled },
        row => row.enabled ? 'Альтернатива включена: Claude Code идёт в LiteLLM на ' + row.value
                           : 'Альтернатива выключена — основная по подписке')
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }
    const mcc = e.target.closest('[data-mcclear]');
    if (mcc) {
      e.preventDefault(); e.stopImmediatePropagation();
      const pos = mcc.getAttribute('data-mcclear');
      putPosition(pos, { value: null, enabled: false }, r => POS_TITLES[pos] + ': не назначено, версия ' + r.version)
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }

    const row = e.target.closest('[data-chat]');
    if (row) {
      e.preventDefault(); e.stopImmediatePropagation();
      const id = row.getAttribute('data-chat');
      S.chatId = id; PENDING = [];
      loadMessages(id).then(() => go('chat')).catch(() => go('chat'));
      return;
    }

    /* Режим ветки Plan / Act (чат v1.5): взаимоисключающие тумблеры, клик по
       активному выключает оба. Хранится за веткой — PATCH {mode}. */
    const md = e.target.closest('[data-mode]');
    if (md) {
      e.preventDefault(); e.stopImmediatePropagation();
      const ch = DATA.chats.find(c => c.id === S.chatId);
      if (!ch) return;
      const m = md.getAttribute('data-mode');
      const next = ch.mode === m ? null : m;
      api('/api/chats/' + ch.id, { method: 'PATCH', body: JSON.stringify({ mode: next }) })
        .then(res => {
          ch.mode = res.mode || null;
          document.querySelectorAll('.mode-tg').forEach(b =>
            b.setAttribute('aria-pressed', String(b.getAttribute('data-mode') === ch.mode)));
          toast(ch.mode === 'plan' ? 'Режим ветки: Plan — агент только планирует'
              : ch.mode === 'act' ? 'Режим ветки: Act — агент выполняет до результата'
              : 'Режим выключен — поведение по профилю агента');
        })
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }

    /* Конференция v1: участник добавляется и убирается в том же поповере.
       Список уходит PATCH'ем целиком — сервер отбрасывает ведущего и дубли. */
    const cp = e.target.closest('[data-confpick]');
    if (cp) {
      e.preventDefault(); e.stopImmediatePropagation();
      if (cp.getAttribute('data-off') === '1') {
        toast('Этот агент сейчас не подключён', 'no');
        return;
      }
      const pid = cp.getAttribute('data-confpick');
      const ch = DATA.chats.find(c => c.id === S.chatId);
      if (!ch) return;
      const cur = ch.participants || [];
      const next = cur.includes(pid) ? cur.filter(x => x !== pid) : cur.concat(pid);
      api('/api/chats/' + ch.id, { method: 'PATCH', body: JSON.stringify({ participants: next }) })
        .then(res => {
          ch.participants = res.participants || [];
          const box = document.getElementById('popAgentTop');
          if (box && !box.hidden && typeof openPop === 'function' &&
              typeof agentPopHTML === 'function') openPop(box, agentPopHTML());
          toast(ch.participants.length
            ? 'Конференция: ' + ch.participants.map(id => (SPEAK[id] || { name: id }).name).join(', ')
            : 'Конференция выключена — отвечает только ведущий');
        })
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }

    /* Смена собеседника ветки (пункт 3, 28.08): верхний контрол чата.
       Сессия прежнего агента за веткой не тянется, слот сбрасывается на
       дефолт нового — бэкенд делает это в PATCH. */
    const ap = e.target.closest('[data-agentpick]');
    if (ap) {
      e.preventDefault(); e.stopImmediatePropagation();
      if (ap.getAttribute('data-off') === '1') {
        toast('Этот агент сейчас не подключён', 'no');
        return;
      }
      const aid = ap.getAttribute('data-agentpick');
      const ch = DATA.chats.find(c => c.id === S.chatId);
      closePops();
      if (!ch || ch.agent === aid) return;
      api('/api/chats/' + ch.id, { method: 'PATCH', body: JSON.stringify({ agent: aid }) })
        .then(async () => {
          await loadThreads(ch.id);
          await loadMessages(ch.id);
          render();
          toast('Теперь в ветке отвечает ' + ((SPEAK[aid] || {}).name || aid));
        })
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }

    const un = e.target.closest('[data-unattach]');
    if (un) {
      e.preventDefault(); e.stopImmediatePropagation();
      PENDING.splice(+un.getAttribute('data-unattach'), 1);
      renderAttach();
      return;
    }

    const at = e.target.closest('[data-act="attach"]');
    if (at) {
      e.preventDefault(); e.stopImmediatePropagation();
      const inp = document.getElementById('chatFile');
      if (inp) inp.click();
      return;
    }

    /* Аккордеоны направлений под картой: свой стейт, карту не трогают */
    const layer = e.target.closest('[data-layer]');
    if (layer) {
      e.preventDefault(); e.stopImmediatePropagation();
      const id = layer.getAttribute('data-layer');
      S.mapAccOpen[id] = !S.mapAccOpen[id];
      render();
      return;
    }

    /* Аналитика: живой период 7/14/30/90 дней — и для виджетов, и для деталей */
    const pd = e.target.closest('[data-period]');
    if (pd) {
      e.preventDefault(); e.stopImmediatePropagation();
      S.anDays = +pd.getAttribute('data-period');
      if (S.route === 'andetail') { render(); loadAnalyticsDetail(); return; }
      loadAnalytics().then(() => render())
        .catch(err => toast('Не вышло: ' + err.message, 'no'));
      return;
    }

    /* Журнал вызовов — живой, из call_journal (дельта 5) */
    const jl = e.target.closest('[data-act="agents-log"]');
    if (jl) {
      e.preventDefault(); e.stopImmediatePropagation();
      openJournalDialog();
      return;
    }

    /* Библиотека: удаление файла — карточка помечается удалённой */

    /* Утверждение: решения и комментарии уходят в API, а не в память страницы */
    const doBtn = e.target.closest('[data-do]');
    if (doBtn) {
      e.preventDefault(); e.stopImmediatePropagation();
      decideApproval(doBtn.getAttribute('data-id'), doBtn.getAttribute('data-do'));
      return;
    }
    const undoBtn = e.target.closest('[data-undo]');
    if (undoBtn) {
      e.preventDefault(); e.stopImmediatePropagation();
      decideApproval(undoBtn.getAttribute('data-undo'), 'reopen');
      return;
    }
    const cmtSend = e.target.closest('[data-cmtsend]');
    if (cmtSend) {
      e.preventDefault(); e.stopImmediatePropagation();
      sendApprComment(cmtSend.getAttribute('data-cmtsend'));
      return;
    }

    /* Повтор прерванного обмена (дельта 5) */
    const rt = e.target.closest('[data-retry]');
    if (rt) {
      e.preventDefault(); e.stopImmediatePropagation();
      rt.disabled = true; rt.textContent = 'Повторяю…';
      api('/api/chats/' + S.chatId + '/retry', { method: 'POST' })
        .then(() => loadMessages(S.chatId)).then(() => render())
        .catch(err => {
          toast('Не вышло: ' + err.message, 'no');
          loadMessages(S.chatId).then(() => render()).catch(() => {});
        });
      return;
    }

    /* Закрытие панели задачи — без пересборки всего экрана */
    const evc = e.target.closest('[data-ev-close]');
    if (evc && S.route === 'calendar') {
      e.preventDefault(); e.stopImmediatePropagation();
      S.eventId = null;
      document.querySelectorAll('.fc-ev[data-sel]').forEach(el => el.removeAttribute('data-sel'));
      renderCalSide();
      return;
    }

    const act = e.target.closest('[data-act]');
    if (act && S.eventId) {
      const a = act.getAttribute('data-act');
      if (a === 'ev-done' || a === 'ev-move') {
        const tid = String(S.eventId).replace(/^ev-/, '');
        if (TASKS[tid]) {
          e.preventDefault(); e.stopImmediatePropagation();
          (a === 'ev-done' ? toggleDone(tid, null) : moveTask(tid));
        }
      }
    }
  }, true);

  /* Поле выбора файла живёт внутри перерисовываемого экрана — вешаем делегатом */
  document.addEventListener('change', function (e) {
    if (e.target && e.target.id === 'chatFile' && e.target.files.length) {
      pickFiles(e.target.files);
      e.target.value = '';
    }
  });

  /* Комбобокс позиции: фокус открывает ПОЛНЫЙ список (текущее значение —
     не фильтр, текст выделяется и заменяется вводом); фильтр — только
     после собственного ввода (data-dirty). */
  document.addEventListener('focusin', function (e) {
    const t = e.target;
    if (t && t.matches && t.matches('[data-mcinput]')) {
      t.dataset.dirty = '';
      t.select();
      renderMcList(t.getAttribute('data-mcinput'));
    }
  });
  document.addEventListener('input', function (e) {
    const t = e.target;
    if (t && t.matches && t.matches('[data-mcinput]')) {
      t.dataset.dirty = '1';
      renderMcList(t.getAttribute('data-mcinput'));
    }
  });
  /* mousedown, а не click: выбор должен успеть раньше blur поля ввода */
  document.addEventListener('mousedown', function (e) {
    if (!e.target.closest) return;
    const opt = e.target.closest('[data-mcpick]');
    if (opt) {
      e.preventDefault();
      pickMcModel(opt.getAttribute('data-mcpick'), opt.getAttribute('data-mid'));
      return;
    }
    /* Стрелка раскрытия: открыть полный список или закрыть открытый */
    const arrow = e.target.closest('[data-mcarrow]');
    if (arrow) {
      e.preventDefault();
      const pos = arrow.getAttribute('data-mcarrow');
      const box = document.querySelector('[data-mclist="' + pos + '"]');
      const inp = document.querySelector('[data-mcinput="' + pos + '"]');
      if (box && !box.hidden) {
        resetMcInput(pos);
        closeMcLists();
        if (inp) inp.blur();
      } else if (inp) {
        inp.focus();   /* focusin откроет полный список */
      }
      return;
    }
    if (!e.target.closest('.mc-combo')) {
      const open = document.querySelector('.mc-list:not([hidden])');
      if (open) {
        resetMcInput(open.getAttribute('data-mclist'));
        closeMcLists();
      }
    }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    const open = document.querySelector('.mc-list:not([hidden])');
    if (open) {
      resetMcInput(open.getAttribute('data-mclist'));
      closeMcLists();
    }
  });

  /* Перетаскивание файла прямо в переписку — тот же путь, что и скрепка */
  ['dragover', 'drop'].forEach(type => {
    document.addEventListener(type, function (e) {
      const zone = e.target.closest && e.target.closest('.chat');
      if (!zone || S.route !== 'chat') return;
      e.preventDefault();
      if (type === 'drop' && e.dataTransfer && e.dataTransfer.files.length) {
        pickFiles(e.dataTransfer.files);
      }
    });
  });

  /* После каждой перерисовки чипы вложений возвращаются на место */
  const _afterRender = window.afterRender;
  window.afterRender = function () {
    if (typeof _afterRender === 'function') _afterRender();
    if (S.route === 'chat') renderAttach();
    if (S.route === 'agent') agentMounted();
    if (S.route === 'library') libMounted();
    if (S.route === 'analytics') anMounted();
    if (S.route === 'andetail') loadAnalyticsDetail();
    if (S.route === 'mail') mailFramesMounted();
    if (S.route === 'calendar' && S.calTab === 'map') loadMapTasks();
  };

  // --------------------------------------------------------------------- почта
  //
  // Экран «Почта» — два столбца одного контура. Входящие приходят сами
  // (POST /inbox от воркера Cloudflare), исходящие уходят только отсюда и
  // только по нажатию владельца: у агентов маршрута отправки нет вовсе, и
  // диалог письма умеет сохранить черновик, но не отправить его. Отправка —
  // отдельное действие с подтверждением, потому что отзыву она не подлежит.

  const BODIES = {};   /* тела входящих: тянутся из библиотеки по нажатию */

  const mailWhen = iso => iso
    ? new Date(iso).toLocaleString('ru-RU',
        { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
    : '';

  function inRow(x) {
    return {
      id: x.id, from: x.from_addr, to: x.to_addr, subject: x.subject,
      when: mailWhen(x.received_at), kind: x.kind, status: x.status,
      body_ref: x.body_ref,
      body: BODIES[x.id] !== undefined ? BODIES[x.id] : null
    };
  }

  /* Ответ Cloudflare messageId не возвращает и заворачивает полезное в result —
     читаем оба вида, чтобы строка под письмом не врала при смене формы ответа. */
  function cfResult(x) {
    const r = x.cf_response;
    if (!r) return null;
    return (r.result && typeof r.result === 'object') ? r.result : r;
  }

  function outNote(x) {
    const r = cfResult(x);
    if (!r) return '';
    const len = k => ((r[k] || []).length);
    const mid = r.message_id ? ' Идентификатор: ' + r.message_id : '';
    if (len('permanent_bounces')) return 'Отказ: адрес не принимает почту. Такие письма портят репутацию домена — адрес лучше убрать.';
    if (len('suppressed_recipients')) return 'Адрес в списке подавленных у Cloudflare — письмо не отправлялось.';
    if (len('delivered')) return 'Доставлено.' + mid;
    if (len('queued')) return 'Cloudflare принял письмо в очередь на доставку.' + mid;
    return 'Ответ Cloudflare получен.';
  }

  function outRow(x) {
    const r = cfResult(x);
    return {
      id: x.id, to: x.to_address, subject: x.subject, text: x.body_text,
      version: x.version || 1, message_id: x.message_id || null, sent_at: x.sent_at,
      when: mailWhen(x.created_at), status: x.status, thread_id: x.thread_id,
      by: x.created_by === 'max' ? 'тебя' : x.created_by,
      bounced: !!(r && (r.permanent_bounces || []).length),
      note: x.status === 'failed' ? (x.error || '') : outNote(x)
    };
  }

  async function loadMail() {
    const [i, o] = await Promise.all([
      api('/api/inbox?limit=200'),
      api('/api/outbox?limit=200')
    ]);
    window.MAIL = {
      inbox: (i.items || []).map(inRow),
      counts: i.counts || {},
      outbox: (o.items || []).map(outRow),
      ocounts: o.counts || {},
      daily: o.daily || null,
      bounce: o.bounce_7d || null,
      signature: o.signature || null
    };
  }

  async function mailRefresh() {
    try { await loadMail(); render(); } catch (e) { toast('Почта не обновилась: ' + e.message, 'no'); }
  }

  function mailIn(id) { return ((window.MAIL || {}).inbox || []).find(x => x.id === id); }
  function mailOut(id) { return ((window.MAIL || {}).outbox || []).find(x => x.id === id); }

  const IN_ST_NAME = { new: 'новое', read: 'прочитано', routed: 'в работе', archived: 'в архиве' };

  async function setInStatus(id, status) {
    try {
      await api('/api/inbox/' + id, { method: 'PATCH', body: JSON.stringify({ status }) });
      await loadMail(); render();
      toast('Письмо: ' + (IN_ST_NAME[status] || status));
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
  }

  async function setInKind(id, kind) {
    try {
      await api('/api/inbox/' + id, { method: 'PATCH', body: JSON.stringify({ kind }) });
      await loadMail(); render();
      toast('Тип письма сохранён');
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); await mailRefresh(); }
  }

  /* Полный вид письма (А1, 08.09): по клику карточка раскрывается, письмо
     тянется целиком с сервера — исходящее ровно в том виде, как его соберёт
     путь отправки (с подписью), входящее — с телом из библиотеки. */
  window.MAILFULL = window.MAILFULL || {};
  async function loadMailFull(id, side, force) {
    if (!force && window.MAILFULL[id]) return window.MAILFULL[id];
    const path = side === 'in' ? '/api/inbox/' + id : '/api/outbox/' + id;
    window.MAILFULL[id] = await api(path);
    return window.MAILFULL[id];
  }
  async function toggleMail(id, side) {
    if (S.mailOpen[id]) { delete S.mailOpen[id]; render(); return; }
    S.mailOpen[id] = true;
    render();
    try { await loadMailFull(id, side, true); }
    catch (e) { toast('Письмо не открылось: ' + e.message, 'no'); delete S.mailOpen[id]; }
    render();
  }

  /* iframe без скриптов внутри, но с allow-same-origin: высота подгоняется
     снаружи по содержимому — письмо читается целиком, без второй прокрутки */
  function fitFrame(f) {
    try {
      const h = f.contentDocument && f.contentDocument.documentElement
        ? f.contentDocument.documentElement.scrollHeight : 0;
      if (h) f.style.height = Math.min(Math.max(h + 8, 120), 4000) + 'px';
    } catch (e) { /* песочница без доступа — останется min-height */ }
  }
  function mailFramesMounted() {
    document.querySelectorAll('iframe.mail-frame, iframe.mail-prev-frame').forEach(f => {
      if (f.dataset.fit) return;
      f.dataset.fit = '1';
      f.addEventListener('load', () => fitFrame(f));
      fitFrame(f);
    });
  }

  /* Html собирается из текста абзац в абзац: обе версии письма обязаны
     говорить одно и то же, а править разметку руками владельцу незачем. */
  function textToHtml(t) {
    return String(t).trim().split(/\n{2,}/)
      .map(par => '<p>' + esc(par).replace(/\n/g, '<br>') + '</p>').join('\n');
  }

  /* Редактор письма (А1, 08.09): на всю ширину панели, полный текст,
     Кому и Тема там же, предпросмотр html абзац в абзац рядом (на телефоне —
     вкладкой). Сохранение — новая версия черновика на сервере. */
  function openMailDialog(o) {
    if (document.getElementById('mailEditor')) return;
    const opts = o || {};
    const sig = (window.MAIL || {}).signature;
    const el = document.createElement('div');
    el.id = 'mailEditor';
    el.className = 'mail-editor';
    el.innerHTML =
      '<div class="mail-editor-card" role="dialog" aria-label="' + (opts.id ? 'Правка черновика' : 'Новое письмо') + '">' +
        '<div class="mail-editor-head"><h3>' + (opts.id ? 'Правка черновика' + (opts.version ? ' · v' + opts.version : '') : 'Новое письмо') + '</h3>' +
          '<button class="btn btn-primary" data-save="1">' + ico('check', 15, 2.2) + 'Сохранить' + (opts.id ? ' версию' : ' черновик') + '</button>' +
          '<button class="btn btn-lt" data-cancel="1">Отмена</button></div>' +
        '<div class="mail-editor-body">' +
          '<div class="mail-fields">' +
            '<label>Кому<input id="mlTo" maxlength="320" value="' + esc(opts.to || '') + '" placeholder="имя@домен"></label>' +
            '<label>Тема<input id="mlSubj" maxlength="200" value="' + esc(opts.subject || '') + '" placeholder="О чём письмо"></label>' +
          '</div>' +
          '<span class="seg seg-lt mail-tabs" role="group" aria-label="Вкладка">' +
            '<button type="button" data-mltab="text" aria-pressed="true">Текст</button>' +
            '<button type="button" data-mltab="prev" aria-pressed="false">Предпросмотр</button></span>' +
          '<div class="mail-split" data-tab="text">' +
            '<div class="mail-pane-text"><div class="mail-pane-head">Текст письма</div>' +
              '<textarea id="mlText" class="mail-ta" maxlength="40000" spellcheck="true" ' +
                'placeholder="Письмо человеку, а не рассылка: почему пишешь именно ему.">' + esc(opts.text || '') + '</textarea></div>' +
            '<div class="mail-pane-prev"><div class="mail-pane-head">Как увидит получатель ' +
              '<span class="hint-lt" style="text-transform:none;letter-spacing:0;font-weight:400">html абзац в абзац + подпись</span></div>' +
              '<iframe id="mlPrev" class="mail-prev-frame" sandbox="allow-same-origin" title="Предпросмотр" srcdoc=""></iframe></div>' +
          '</div>' +
        '</div>' +
        '<div class="mail-editor-foot">' +
          '<span class="hint">Html-версия собирается из текста абзац в абзац. Подпись подставится при отправке' +
            (sig ? ': ' + esc(sig.text.split('\n')[0]) + '…' : '') + '. Диалог только сохраняет — письмо уходит отдельным нажатием «Отправить».</span>' +
        '</div>' +
      '</div>';
    document.body.appendChild(el);
    const to = document.getElementById('mlTo');
    const ta = document.getElementById('mlText');
    const prev = document.getElementById('mlPrev');
    const grow = () => { ta.style.height = 'auto'; ta.style.height = Math.max(ta.scrollHeight + 4, parseFloat(getComputedStyle(ta).minHeight) || 0) + 'px'; };
    let timer = null;
    const preview = () => {
      prev.srcdoc = mailFrameDoc(textToHtml(ta.value) + (sig ? '\n' + sig.html : ''));
    };
    ta.addEventListener('input', () => { grow(); clearTimeout(timer); timer = setTimeout(preview, 250); });
    prev.addEventListener('load', () => fitFrame(prev));
    grow(); preview();
    (opts.to ? ta : to).focus();

    el.addEventListener('click', async ev => {
      const tab = ev.target.closest('[data-mltab]');
      if (tab) {
        const t = tab.getAttribute('data-mltab');
        el.querySelector('.mail-split').setAttribute('data-tab', t);
        el.querySelectorAll('[data-mltab]').forEach(b => b.setAttribute('aria-pressed', String(b.getAttribute('data-mltab') === t)));
        if (t === 'prev') { preview(); setTimeout(() => fitFrame(prev), 60); }
        return;
      }
      if (ev.target.closest('[data-cancel]')) { el.remove(); return; }
      if (!ev.target.closest('[data-save]')) return;
      const text = ta.value.trim();
      const body = {
        to_address: to.value.trim(),
        subject: document.getElementById('mlSubj').value.trim(),
        body_text: text,
        body_html: textToHtml(text)
      };
      if (!body.to_address) { toast('Не указан адрес', 'no'); to.focus(); return; }
      if (!body.subject) { toast('У письма должна быть тема', 'no'); return; }
      if (!text) { toast('Пустое письмо не сохраняю', 'no'); ta.focus(); return; }
      const btn = ev.target.closest('[data-save]');
      btn.disabled = true;
      try {
        let saved;
        if (opts.id) {
          saved = await api('/api/outbox/' + opts.id, { method: 'PATCH', body: JSON.stringify(body) });
          delete window.MAILFULL[opts.id];
          S.mailOpen[opts.id] = true;
        } else {
          body.created_by = 'max';
          if (opts.thread_id) body.thread_id = opts.thread_id;
          saved = await api('/api/outbox', { method: 'POST', body: JSON.stringify(body) });
          if (opts.thread_id && opts.markRouted) {
            try {
              await api('/api/inbox/' + opts.thread_id,
                        { method: 'PATCH', body: JSON.stringify({ status: 'routed' }) });
            } catch (e3) { /* черновик уже создан — статус входящего не критичен */ }
          }
          S.mailStatus = 'draft';
          S.mailCol = 'out';
        }
        el.remove();
        await loadMail();
        if (opts.id) { try { await loadMailFull(opts.id, 'out', true); } catch (e4) { /* карточка подтянет */ } }
        render();
        toast(opts.id ? 'Сохранена версия v' + (saved.version || '') : 'Черновик готов — проверь и отправь');
      } catch (e2) { btn.disabled = false; toast('Не вышло: ' + e2.message, 'no'); }
    });
  }

  /* Подтверждение отправки — полный рендер письма (From, Кому, Тема, тело
     с подписью) и одна кнопка. Переход approved → sent делает только она. */
  async function confirmSend(id) {
    const m = mailOut(id);
    if (!m || document.getElementById('mailSendDialog')) return;
    let F;
    try { F = await loadMailFull(id, 'out', true); }
    catch (e) { toast('Не собрал письмо: ' + e.message, 'no'); return; }
    const r = F.render;
    const d = (window.MAIL || {}).daily;
    const el = document.createElement('div');
    el.id = 'mailSendDialog';
    el.className = 'pick-wrap';
    el.innerHTML =
      '<div class="pick-card mail-confirm" role="dialog" aria-label="Отправить письмо">' +
        '<h3>Відправити лист?</h3>' +
        '<div class="mail-hdr" style="border-top:0;margin-top:0">' +
          mailRow('От', esc(r.from_name) + ' &lt;' + esc(r.from_address) + '&gt;') +
          mailRow('Кому', '<b>' + esc(r.to_address) + '</b>') +
          mailRow('Тема', '<b>' + esc(r.subject) + '</b>') +
        '</div>' +
        mailFrameHTML(r.html) +
        '<div class="hint" style="margin-top:10px">Уйдёт с ' + esc(r.from_address) + ' сразу и отзыву не подлежит. ' +
          'Подпись уже в письме выше.' + (d ? ' Сегодня ушло ' + d.sent_today + ' из ' + d.limit + '.' : '') + '</div>' +
        '<div style="display:flex;gap:8px;margin-top:12px">' +
          '<button class="btn btn-primary" data-sendnow="1">' + ico('send', 15, 2) + 'Так, відправити</button>' +
          '<button class="btn btn-lt" data-cancel="1">Отмена</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(el);
    mailFramesMounted();
    el.addEventListener('click', async ev => {
      if (ev.target === el || ev.target.closest('[data-cancel]')) { el.remove(); return; }
      if (!ev.target.closest('[data-sendnow]')) return;
      const btn = ev.target.closest('[data-sendnow]');
      btn.disabled = true;
      btn.textContent = 'Відправляю…';
      try {
        const row = await api('/api/outbox/' + id,
                              { method: 'PATCH', body: JSON.stringify({ action: 'approve' }) });
        el.remove();
        if (S.mailStatus === 'draft') S.mailStatus = 'all';
        S.mailOpen[id] = true;
        delete window.MAILFULL[id];
        await loadMail();
        try { await loadMailFull(id, 'out', true); } catch (e5) { /* карточка покажет статус из ленты */ }
        render();
        toast(row.status === 'sent' ? 'Письмо ушло' + (row.message_id ? ' · ' + row.message_id : '')
                                    : 'Не ушло: ' + (row.error || 'см. карточку'),
              row.status === 'sent' ? 'ok' : 'no');
      } catch (e2) {
        el.remove();
        await mailRefresh();
        toast(e2.status === 429 ? e2.message : 'Не вышло: ' + e2.message, 'no');
      }
    });
  }

  async function cancelOut(id) {
    try {
      await api('/api/outbox/' + id, { method: 'PATCH', body: JSON.stringify({ action: 'cancel' }) });
      if (S.mailStatus === 'draft') S.mailStatus = 'all';
      await loadMail(); render();
      toast('Письмо отменено');
    } catch (e) { toast('Не вышло: ' + e.message, 'no'); }
  }

  document.addEventListener('click', function (e) {
    if (!e.target.closest) return;

    /* Переход на экран разделом навигации: перерисовка уже случилась на
       прежних данных, здесь подтягиваем свежие. */
    if (e.target.closest('[data-nav="mail"]')) { mailRefresh(); return; }

    const show = e.target.closest('[data-mailshow]');
    if (show) {
      const card = show.closest('[data-mailopen]');
      toggleMail(show.getAttribute('data-mailshow'), card ? card.getAttribute('data-side') : 'out');
      return;
    }
    const mv = e.target.closest('[data-mailview]');
    if (mv) { S.mailView[mv.getAttribute('data-id')] = mv.getAttribute('data-mailview'); render(); return; }

    const st = e.target.closest('[data-mailst]');
    if (st) { setInStatus(st.getAttribute('data-id'), st.getAttribute('data-mailst')); return; }

    const rep = e.target.closest('[data-mailreply]');
    if (rep) {
      const m = mailIn(rep.getAttribute('data-mailreply'));
      if (!m) return;
      const subj = m.subject || 'без темы';
      openMailDialog({
        to: m.from,
        subject: /^re:/i.test(subj) ? subj : 'Re: ' + subj,
        thread_id: m.id,
        markRouted: m.status !== 'archived'
      });
      return;
    }

    if (e.target.closest('[data-mailnew]')) { openMailDialog({}); return; }

    const ed = e.target.closest('[data-mailedit]');
    if (ed) {
      const m = mailOut(ed.getAttribute('data-mailedit'));
      if (m) openMailDialog({ id: m.id, to: m.to, subject: m.subject, text: m.text, version: m.version });
      return;
    }

    const snd = e.target.closest('[data-mailsend]');
    if (snd) { confirmSend(snd.getAttribute('data-mailsend')); return; }

    const cnl = e.target.closest('[data-mailcancel]');
    if (cnl) { cancelOut(cnl.getAttribute('data-mailcancel')); return; }

    /* Клик по карточке письма (не по кнопке, не по ссылке внутри) — раскрыть целиком */
    const card = e.target.closest('[data-mailopen]');
    if (card && !e.target.closest('button, a, select, input, textarea, details, summary, iframe')) {
      if (window.getSelection && String(window.getSelection())) return;   /* выделяли текст — не сворачиваем */
      toggleMail(card.getAttribute('data-mailopen'), card.getAttribute('data-side'));
    }
  });

  document.addEventListener('change', function (e) {
    const sel = e.target.closest && e.target.closest('[data-mailkind]');
    if (sel && sel.value) setInKind(sel.getAttribute('data-mailkind'), sel.value);
  });

  // ------------------------------------------------------------------ старт

  async function boot() {
    const step = async (name, fn) => {
      try { await fn(); } catch (e) { console.warn(name + ':', e.message); }
    };
    await step('собеседники', loadAgents);
    await step('проекты', loadProjects);
    await step('состав', loadOwners);
    await step('цели', loadGoals);
    await step('модели Арчи', loadArchie);
    await step('утверждение', loadApprovals);
    await step('почта', loadMail);
    await step('ветки', async () => { await loadThreads(); await loadMessages(S.chatId); });

    if (typeof window.sendMessage === 'function') window.sendMessage = liveSend;

    /* Штамп сборки в подвале — ответ на «какая версия сейчас живая».
       Строка компактная, подсказка при наведении — коммит и время. */
    api('/health').then(h => {
      const el = document.getElementById('buildTag');
      if (!el) return;
      if (!h.build) { el.textContent = 'сборка неизвестна'; return; }
      const parts = String(h.build).split('·');
      const hash = (parts[0] || '').trim();
      const when = (parts[1] || '').trim();
      el.textContent = 'сборка ' + h.build;
      el.title = 'Коммит ' + hash + (when ? ', собрано ' + when : '') +
                 ' — последнее изменение интерфейса';
    }).catch(() => {
      const el = document.getElementById('buildTag');
      if (el) el.textContent = 'сборка неизвестна';
    });

    render();
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
