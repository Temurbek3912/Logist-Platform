// Проверка «приложение открывается без связи» без браузера (scripts/e2e-shell.py проверяет то же в Chromium).
//
//  1. public/sw.js — ЧИСТЫЕ функции: какие файлы считаются оболочкой, что можно класть в кэш, какие запросы
//     обслуживаются из кэша. Сам воркер (кэш, события) в Node не запускается — его проверяет e2e-shell.py.
//  2. src/snapshot.js — снимок рейса на телефоне: чужой, просроченный, испорченный, «из будущего», без места.
//  3. index.html и vite.config.js — то, на что опирается воркер (шрифты не блокируют показ, имена файлов с хешем).
//
// Запуск: npx tsx scripts/shell-check.mjs
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { SNAPSHOT_KEY, SNAPSHOT_MAX_AGE_MS, clearSnapshot, loadSnapshot, pruneSnapshot, saveSnapshot } from '../src/snapshot.js';
import { registerServiceWorker } from '../src/registerSW.js';

let passed = 0;
let failed = 0;
function check(name, cond, extra = '') {
  if (cond) {
    passed += 1;
    console.log(`OK   ${name}`);
  } else {
    failed += 1;
    console.log(`FAIL ${name} ${extra}`);
  }
}

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(here, '..');

// public/sw.js — обычный скрипт воркера, не модуль: загружаем его в «песочницу» как есть (в ней нет self,
// поэтому обработчики событий не навешиваются, а чистые функции выставлены через module.exports).
const sandbox = { module: { exports: {} }, URL, console };
vm.runInNewContext(fs.readFileSync(path.join(root, 'public/sw.js'), 'utf8'), sandbox);
const sw = sandbox.module.exports;

// ------------------------------------------------------------------ 1. extractShellUrls
const SCOPE = 'https://driver.example/';
const VITE_HTML = `<!DOCTYPE html><html><head>
  <link rel="manifest" href="/manifest.webmanifest" />
  <link rel="icon" href="/icon.svg" type="image/svg+xml" />
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=X" rel="stylesheet" media="print" onload="this.media='all'">
  <script type="module" crossorigin src="/assets/index-AbC123.js"></script>
  <link rel="modulepreload" crossorigin href="/assets/vendor-9z9z.js">
  <link rel="stylesheet" crossorigin href="/assets/index-De45.css">
</head><body><div id="root"></div></body></html>`;

check('extractShellUrls: скрипт, стиль и modulepreload своего источника — в порядке появления',
  JSON.stringify(sw.extractShellUrls(VITE_HTML, SCOPE)) === JSON.stringify([
    'https://driver.example/assets/index-AbC123.js', 'https://driver.example/assets/vendor-9z9z.js',
    'https://driver.example/assets/index-De45.css']),
  JSON.stringify(sw.extractShellUrls(VITE_HTML, SCOPE)));
check('extractShellUrls: шрифты Google (чужой источник) не попадают', !sw.extractShellUrls(VITE_HTML, SCOPE).some((u) => u.includes('googleapis')));
check('extractShellUrls: иконка, манифест и preconnect — не оболочка',
  !sw.extractShellUrls(VITE_HTML, SCOPE).some((u) => /icon|manifest/.test(u)));
check('extractShellUrls: подкаталог (scope /app/) и относительные адреса',
  JSON.stringify(sw.extractShellUrls('<script src="./assets/a.js"></script><link rel="stylesheet" href="assets/b.css">', 'https://h.example/app/'))
    === JSON.stringify(['https://h.example/app/assets/a.js', 'https://h.example/app/assets/b.css']));
check('extractShellUrls: одинарные кавычки, без кавычек, другой порядок атрибутов, заглавные теги',
  JSON.stringify(sw.extractShellUrls("<SCRIPT SRC='/assets/q.js'></SCRIPT><LINK href=/assets/w.css REL=stylesheet>", SCOPE))
    === JSON.stringify(['https://driver.example/assets/q.js', 'https://driver.example/assets/w.css']));
check('extractShellUrls: rel из нескольких слов («stylesheet preload») распознаётся',
  sw.extractShellUrls('<link rel="preload stylesheet" href="/assets/m.css">', SCOPE).length === 1);
check('extractShellUrls: скрипт, закомментированный в HTML, игнорируется',
  sw.extractShellUrls('<!-- <script src="/assets/old.js"></script> --><script src="/assets/new.js"></script>', SCOPE).length === 1);
check('extractShellUrls: встроенный скрипт без src и data-src не считаются',
  sw.extractShellUrls('<script>var a=1</script><script data-src="/assets/x.js"></script>', SCOPE).length === 0);
check('extractShellUrls: адрес с #хвостом очищается, повторы схлопываются',
  JSON.stringify(sw.extractShellUrls('<script src="/assets/a.js#x"></script><script src="/assets/a.js"></script>', SCOPE))
    === JSON.stringify(['https://driver.example/assets/a.js']));
check('extractShellUrls: data:, javascript: и чужой источник отбрасываются',
  sw.extractShellUrls('<script src="data:text/javascript,1"></script><script src="javascript:1"></script><script src="https://evil.example/a.js"></script>', SCOPE).length === 0);
check('extractShellUrls: мусор и пустая строка → пусто, без исключений',
  sw.extractShellUrls('', SCOPE).length === 0 && sw.extractShellUrls('<<<script src=', SCOPE).length === 0 && sw.extractShellUrls(undefined, SCOPE).length === 0);

// ------------------------------------------------------------------ 2. isCacheableHtml / isShellAssetRequest
const res = (over = {}) => ({ ok: true, type: 'basic', redirected: false, headers: { get: () => 'text/html; charset=utf-8' }, ...over });
check('isCacheableHtml: свой успешный HTML — да', sw.isCacheableHtml(res()) === true);
check('isCacheableHtml: ошибка сервера (500) — нет', sw.isCacheableHtml(res({ ok: false })) === false);
check('isCacheableHtml: чужой/непрозрачный ответ — нет', sw.isCacheableHtml(res({ type: 'opaque' })) === false && sw.isCacheableHtml(res({ type: 'cors' })) === false);
check('isCacheableHtml: перенаправление (например, на страницу входа провайдера связи) — нет', sw.isCacheableHtml(res({ redirected: true })) === false);
check('isCacheableHtml: не HTML (JSON, картинка) — нет', sw.isCacheableHtml(res({ headers: { get: () => 'application/json' } })) === false);
check('isCacheableHtml: нет заголовка типа / нет ответа — нет',
  sw.isCacheableHtml(res({ headers: { get: () => null } })) === false && sw.isCacheableHtml(null) === false);

const O = 'https://driver.example';
check('isShellAssetRequest: скрипт и стиль своего источника — из кэша',
  sw.isShellAssetRequest('GET', O, O, 'script') && sw.isShellAssetRequest('GET', O, O, 'style') && sw.isShellAssetRequest('GET', O, O, 'worker'));
check('isShellAssetRequest: запросы к серверу (fetch/XHR, destination пустой) НИКОГДА не из кэша',
  sw.isShellAssetRequest('GET', O, O, '') === false);
check('isShellAssetRequest: POST и чужой источник — нет',
  sw.isShellAssetRequest('POST', O, O, 'script') === false && sw.isShellAssetRequest('GET', 'https://api.example', O, 'script') === false);
check('isShellAssetRequest: картинки, шрифты, документы — нет',
  ['image', 'font', 'document', 'iframe', 'audio'].every((d) => sw.isShellAssetRequest('GET', O, O, d) === false));

// ------------------------------------------------------------------ 3. index.html и конфигурация сборки
const indexHtml = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
// <noscript> не в счёт: там обычная ссылка нужна как раз тем, у кого не работает JavaScript (а значит, и всё приложение).
const links = indexHtml.replace(/<noscript>[\s\S]*?<\/noscript>/gi, '').match(/<link\b[^>]*>/gi) || [];
const foreignSheets = links.filter((l) => /rel="stylesheet"/i.test(l) && /href="https?:\/\//i.test(l));
check('index.html: есть внешние стили (шрифты) — проверка ниже осмысленна', foreignSheets.length > 0);
check('index.html: внешние стили не блокируют показ (media="print" + onload), иначе при «связь есть, данных нет» страница зависает',
  foreignSheets.every((l) => /media="print"/i.test(l) && /onload="this\.media='all'"/i.test(l)), foreignSheets.join('\n'));
check('index.html: для отключённого JavaScript шрифты подключаются обычной ссылкой в <noscript>', /<noscript>\s*<link[^>]*fonts\.googleapis/i.test(indexHtml));
check('index.html: манифест подключён', /rel="manifest"/i.test(indexHtml));
const viteCfg = fs.readFileSync(path.join(root, 'vite.config.js'), 'utf8');
check('vite.config.js: каталог файлов и базовый адрес по умолчанию (воркер ждёт /assets/ с хешем в имени)',
  !/assetsDir|base\s*:|entryFileNames|assetFileNames/.test(viteCfg));
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'public/manifest.webmanifest'), 'utf8'));
check('manifest: start_url внутри области воркера (/)', manifest.start_url === '/');
check('public/sw.js не импортирует модули (importScripts/import) — один самодостаточный файл', !/\bimportScripts\s*\(\s*['"]|^\s*import\s/m.test(fs.readFileSync(path.join(root, 'public/sw.js'), 'utf8').replace(/typeof importScripts/g, '')));

// ------------------------------------------------------------------ 3b. шаблон Android-обёртки (Capacitor)
// Шаблон НЕ проверялся сборкой (нет Android SDK) — здесь только то, что можно проверить без неё: файл читается, поля на месте,
// и в рабочей конфигурации нет того, что ломает безопасность (живая перезагрузка с чужого адреса, открытый http).
{
  const cap = JSON.parse(fs.readFileSync(path.join(root, 'capacitor.config.template.json'), 'utf8'));
  check('capacitor.config.template.json: идентификатор приложения в виде «обратного домена» (его нужно заменить на свой)', /^[a-z][a-z0-9]*(\.[a-z][a-z0-9_]*){2,}$/.test(cap.appId), cap.appId);
  const outDir = (/outDir:\s*['"]([^'"]+)['"]/.exec(viteCfg) || [null, 'dist'])[1]; // без явной настройки Vite собирает в dist
  check('capacitor.config.template.json: webDir совпадает с папкой сборки Vite (outDir)', cap.webDir === outDir, `${cap.webDir} ≠ ${outDir}`);
  check('capacitor.config.template.json: страница грузится по https (безопасный контекст: геолокация, service worker)', cap.server && cap.server.androidScheme === 'https');
  check('capacitor.config.template.json: нет живой перезагрузки с адреса (server.url) и открытого http (cleartext) в рабочем шаблоне', !('url' in cap.server) && !cap.server.cleartext);
  check('capacitor.config.template.json: у приложения есть имя', typeof cap.appName === 'string' && cap.appName.trim().length > 0);
  const readme = fs.readFileSync(path.join(root, 'README.md'), 'utf8');
  check('README описывает замену appId и условие https для API (иначе шаблон легко взять как есть)', /заменить `appId`/.test(readme) && /API должен быть доступен по https/.test(readme));
}

// ------------------------------------------------------------------ 4. регистрация воркера вне продакшена
let threw = false;
try {
  registerServiceWorker(); // в Node import.meta.env нет → «не продакшен»: ничего не делает
} catch (e) {
  threw = true;
}
check('registerServiceWorker: вне продакшена (и без navigator.serviceWorker) ничего не делает и не бросает', !threw);
{
  // С «браузером», где service worker доступен: вне продакшена (vite dev) регистрироваться НЕЛЬЗЯ — воркер кэшировал
  // бы устаревшие модули и мешал правкам. (В продакшене регистрацию проверяет e2e-shell.py: там PROD задан сборкой.)
  const real = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const calls = [];
  Object.defineProperty(globalThis, 'navigator', {
    value: { serviceWorker: { register: (url) => { calls.push(url); return Promise.resolve(); } } }, configurable: true,
  });
  try {
    registerServiceWorker();
  } finally {
    if (real) Object.defineProperty(globalThis, 'navigator', real);
    else delete globalThis.navigator;
  }
  check('registerServiceWorker: в режиме разработки воркер не регистрируется, даже если браузер его поддерживает', calls.length === 0, JSON.stringify(calls));
}

// ------------------------------------------------------------------ 5. снимок рейса
function fakeStorage(initial = {}) {
  const data = { ...initial };
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => { data[k] = String(v); },
    removeItem: (k) => { delete data[k]; },
  };
}
const NOW = 1_700_000_000_000;
const ROUTE = { route_id: 'r1', status: 'active', stops: [{ sequence_no: 0 }, { sequence_no: 1 }] };
const RTO = { is_currently_driving: true, continuous_driving_min: 40 };
const snap = (over = {}) => ({ driverId: 'd1', route: ROUTE, rto: RTO, fetchedAt: NOW - 5 * 60 * 1000, ...over });

{
  const st = fakeStorage();
  check('saveSnapshot: сохраняет и сообщает об успехе', saveSnapshot(st, snap()) === true && SNAPSHOT_KEY in st.data);
  const got = loadSnapshot(st, 'd1', NOW);
  check('loadSnapshot: тот же рейс, счётчик РТО и момент получения', got && got.route.route_id === 'r1' && got.rto.continuous_driving_min === 40 && got.fetchedAt === NOW - 300000, JSON.stringify(got));
  check('loadSnapshot: чужому водителю — ничего', loadSnapshot(st, 'd2', NOW) === null);
  check('loadSnapshot: без водителя (не вошёл) — ничего', loadSnapshot(st, null, NOW) === null && loadSnapshot(st, undefined, NOW) === null);
  check('loadSnapshot: ровно сутки — ещё годится, на минуту больше — нет',
    loadSnapshot(st, 'd1', NOW - 300000 + SNAPSHOT_MAX_AGE_MS) !== null && loadSnapshot(st, 'd1', NOW - 300000 + SNAPSHOT_MAX_AGE_MS + 60000) === null);
  check('loadSnapshot: «из будущего» (часы телефона сдвинули назад) — нет', loadSnapshot(st, 'd1', NOW - 20 * 60 * 1000) === null);
  saveSnapshot(st, snap({ route: null }));
  check('saveSnapshot: рейса нет (завершён/отменён) → старый снимок стирается', !(SNAPSHOT_KEY in st.data) && loadSnapshot(st, 'd1', NOW) === null);
}
{
  const bad = (v) => loadSnapshot(fakeStorage({ [SNAPSHOT_KEY]: v }), 'd1', NOW);
  check('loadSnapshot: не JSON → ничего, без исключения', bad('{не json') === null);
  check('loadSnapshot: пустая запись, null, число → ничего', bad('') === null && bad('null') === null && bad('42') === null);
  check('loadSnapshot: другая версия формата → ничего', bad(JSON.stringify({ ...snap(), v: 2 })) === null);
  check('loadSnapshot: остановки не список / нет route_id → ничего',
    bad(JSON.stringify({ v: 1, ...snap({ route: { route_id: 'r', stops: 'x' } }) })) === null
    && bad(JSON.stringify({ v: 1, ...snap({ route: { stops: [] } }) })) === null);
  check('loadSnapshot: момент получения не число → ничего', bad(JSON.stringify({ v: 1, ...snap({ fetchedAt: 'вчера' }) })) === null);
  check('loadSnapshot: РТО испорчено (строка) → рейс показывается, счётчика нет',
    (() => { const g = bad(JSON.stringify({ v: 1, ...snap({ rto: 'x', fetchedAt: NOW - 1000 }) })); return g && g.route.route_id === 'r1' && g.rto === null; })());
}
{
  const full = { getItem: () => null, setItem: () => { throw new Error('QuotaExceededError'); }, removeItem: () => { throw new Error('x'); } };
  check('saveSnapshot: нет места в памяти → false, не бросает', saveSnapshot(full, snap()) === false);
  let ok = true;
  try { clearSnapshot(full); pruneSnapshot(full, 'd1'); loadSnapshot(full, 'd1', NOW); } catch (e) { ok = false; }
  check('clearSnapshot/pruneSnapshot/loadSnapshot: сломанное хранилище не роняет приложение', ok);
}
{
  const st = fakeStorage();
  saveSnapshot(st, snap());
  pruneSnapshot(st, 'd1');
  check('pruneSnapshot: снимок того же водителя остаётся', SNAPSHOT_KEY in st.data);
  pruneSnapshot(st, 'd2');
  check('pruneSnapshot: снимок другого водителя стирается (не лежит на телефоне, пока не придёт новый)', !(SNAPSHOT_KEY in st.data));
  const st2 = fakeStorage({ [SNAPSHOT_KEY]: '{не json' });
  pruneSnapshot(st2, 'd1');
  check('pruneSnapshot: нечитаемая запись стирается', !(SNAPSHOT_KEY in st2.data));
  const st3 = fakeStorage();
  saveSnapshot(st3, snap());
  clearSnapshot(st3);
  check('clearSnapshot: стирает', !(SNAPSHOT_KEY in st3.data));
}

console.log(`\n${passed} успешно, ${failed} с ошибкой`);
process.exit(failed ? 1 : 0);
