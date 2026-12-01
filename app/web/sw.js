/* Service worker Max Squad.
   Кэшируем только неизменную часть оболочки: шрифты, иконки, календарь, манифест.
   Данные — никогда: за Cloudflare Access истёкшая сессия отдаёт на запрос HTML
   страницы входа, и закэшированный ответ API означал бы показ вчерашнего плана
   как сегодняшнего.

   Навигацию воркер не трогает вовсе — ни из кэша, ни через свой fetch. Причина
   фактическая (08.09.2026): на протухшую сессию Cloudflare отвечает редиректом
   на team-домен, у которого нет заголовков CORS, и вызов fetch внутри воркера в
   этом случае падает ровно так же, как при пропавшей сети. Отличить «нужен вход»
   от «нет связи» воркеру нечем, а любой запасной ответ из кэша в первом случае
   превращается в тупик: человек жмёт «Войти снова», получает вчерашнюю оболочку
   и до формы входа не доходит никогда. Без перехвата навигацию ведёт сам браузер:
   он идёт по редиректу Access и показывает форму, а при отсутствии сети — свою
   страницу об ошибке, честную и понятную.

   Разметка и живой слой из-за этого в кэше не лежат: index.html приходит только
   по сети, а с ним всегда свежий live.js. Для live.js и fonts.css оставлен запас
   из кэша — они запрашиваются уже открытой страницей, и на дрожащей мобильной
   сети запас спасает от пустого экрана. Шрифты и иконки — из кэша: они не
   меняются, а сеть на телефоне дорога. */
const SHELL = 'maxsquad-shell-v13';
const FILES = [
  './fonts.css', './live.js',
  './vendor/fullcalendar/index.global.min.js',
  './vendor/fullcalendar/ru.global.min.js',
  './fonts/inter-latin.woff2', './fonts/inter-latin-ext.woff2',
  './fonts/inter-cyrillic.woff2', './fonts/inter-cyrillic-ext.woff2',
  './static/icons/favicon-32.png', './static/icons/icon-192.png',
  './static/icons/icon-512.png', './static/icons/icon-maskable-512.png',
  './static/icons/apple-touch-icon-180.png',
  './manifest.webmanifest'
];
/* Что должно обновляться сразу, без ожидания новой версии кэша.
   09.09.2026: сюда добавлены office.js, office.css и два json игрового режима. До этого
   они лежали в кэше вечно, и правки не доезжали до телефона — владелец видел версию,
   снятую при первом заходе (у атласов и фона хеш в имени, у этих файлов его нет).
   Тогда же — файлы калибровки: их адрес несёт ?v=<номер сборки>, но номер считается по
   файлам сцены и от правки калибратора не меняется, так что без этой строки он остался
   бы в кэше навсегда — ровно та же ловушка.
   23.11.2026: сюда же app.css — стили приложения, вынесенные из index.html (аудит UI №4).
   Версия кэша v13 — чтобы в углу сцены было видно, что телефон получил этот воркер. */
const FRESH = /\/(live\.js|fonts\.css|app\.css|office\.js|office\.css|office-calibrate\.(js|css)|sprites\.json|office-map-v2\.json)$/;

self.addEventListener('install', e => {
  /* Пофайлово, а не addAll: addAll валит установку целиком, если хотя бы один
     ответ не 200 — а за Cloudflare Access истёкшая сессия отдаёт редирект на
     логин. Оболочка без одной иконки лучше, чем воркер, который не встал. */
  e.waitUntil(
    caches.open(SHELL)
      .then(c => Promise.all(FILES.map(f => c.add(f).catch(err => {
        console.warn('sw: не закэшировал', f, err);
      }))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== SHELL).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function remember(request, response) {
  /* В кэш не кладём ни страницу входа Access, ни разметку: index.html из кэша —
     это и есть тот самый тупик с «Войти снова». */
  const html = (response.headers.get('Content-Type') || '').includes('text/html');
  if (response.ok && response.type === 'basic' && !html) {
    const copy = response.clone();
    caches.open(SHELL).then(c => c.put(request, copy));
  }
  return response;
}

/* Кто ведёт эту страницу. Спрашивает office.js, чтобы показать версию воркера в углу
   сцены: на телефоне иначе не отличить «правку не сделали» от «страницу ведёт старый
   воркер из кэша» (09.09 это стоило круга приёмки). */
self.addEventListener('message', e => {
  if (e.data && e.data.q === 'build' && e.ports && e.ports[0]) {
    e.ports[0].postMessage({ shell: SHELL });
  }
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET') return;
  /* Навигация — мимо воркера: см. заголовок файла. */
  if (e.request.mode === 'navigate') return;
  // Всё, что похоже на данные или на вход в Access, — только из сети.
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/health')
      || url.pathname.includes('cdn-cgi')) return;
  if (url.origin !== self.location.origin) return;

  if (FRESH.test(url.pathname)) {
    /* `cache: 'no-cache'` — обязательно: у статики нет заголовка cache-control, и без
       этого браузер отдаёт свою копию по эвристике, минуя сервер. Именно из-за этого
       09.09 правка игрового режима не доехала до телефона владельца. */
    e.respondWith(
      fetch(e.request, { cache: 'no-cache' })
        .then(resp => remember(e.request, resp))
        .catch(() => caches.match(e.request))
    );
    return;
  }

  e.respondWith(
    caches.match(e.request).then(hit => hit ||
      fetch(e.request).then(resp => remember(e.request, resp)))
  );
});
