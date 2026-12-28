/*
 * Logist — водитель: service worker. Одна задача: чтобы приложение ОТКРЫВАЛОСЬ без связи.
 *
 * Что делает
 *   * Оболочка (HTML + скрипты и стили, перечисленные в нём) кладётся в кэш при установке и обновляется
 *     при каждом удачном заходе. Без связи страница берётся из кэша.
 *   * Заход (навигация): СНАЧАЛА сеть, но не дольше NAV_TIMEOUT_MS. На трассе «связь есть, а данных нет»
 *     хуже честного «нет связи»: если сеть молчит, открываем сохранённую оболочку, а сеть дожидается в
 *     фоне и обновляет кэш для следующего раза.
 *   * Скрипты и стили — из кэша, если там есть (имена у сборки Vite содержат хеш содержимого, поэтому
 *     «из кэша» не значит «устаревшее»), иначе из сети с сохранением.
 *
 * Чего НЕ делает (намеренно)
 *   * Не трогает запросы к серверу (fetch/XHR): у них destination '' — они идут прямо в сеть. Данные
 *     рейса без связи показывает приложение из собственного снимка (src/snapshot.js), а не service worker,
 *     иначе устаревший ответ сервера выглядел бы свежим.
 *   * Не кэширует чужие источники (шрифты Google, и т. п.) и ничего, где в адресе есть секрет: HTML кладётся
 *     под постоянным ключом, а не под адресом захода (в нём может быть `?code=` — код доступа водителя).
 *   * Не работает без «безопасного контекста» (https или localhost): по обычному http в локальной сети
 *     браузер service worker не разрешает вовсе — приложение просто работает как раньше.
 *
 * Допущение: файлы оболочки имеют хеш в имени (так собирает Vite). Без хеша «скрипты из кэша» устаревали бы.
 * Динамические подгрузки (React.lazy) в оболочку не попадают — сейчас их нет; появятся — добавить
 * `<link rel="modulepreload">` или расширить extractShellUrls.
 */
'use strict';

var CACHE = 'logist-driver-shell';
var NAV_TIMEOUT_MS = 3000;
var CACHED_DESTINATIONS = ['script', 'style', 'worker'];

function noop() {}

// ----------------------------------------------------------------------------- чистые функции (проверяются в Node)

// Достаёт из HTML адреса скриптов и стилей своего источника: то, без чего страница не оживёт.
function extractShellUrls(html, baseUrl) {
  var base = new URL(baseUrl);
  var found = [];
  var tags = String(html).replace(/<!--[\s\S]*?-->/g, '').match(/<(?:script|link)\b[^>]*>/gi) || [];
  tags.forEach(function (tag) {
    var ref;
    if (/^<script/i.test(tag)) {
      ref = attr(tag, 'src');
    } else {
      var rel = (attr(tag, 'rel') || '').toLowerCase().split(/\s+/);
      if (rel.indexOf('stylesheet') === -1 && rel.indexOf('modulepreload') === -1) return;
      ref = attr(tag, 'href');
    }
    if (!ref) return;
    var u;
    try {
      u = new URL(ref, base);
    } catch (e) {
      return;
    }
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || u.origin !== base.origin) return;
    u.hash = '';
    if (found.indexOf(u.href) === -1) found.push(u.href);
  });
  return found;
}

function attr(tag, name) {
  var m = new RegExp('(?:^|\\s)' + name + '\\s*=\\s*(?:"([^"]*)"|\'([^\']*)\'|([^\\s"\'>]+))', 'i').exec(tag);
  if (!m) return null;
  return m[1] !== undefined ? m[1] : m[2] !== undefined ? m[2] : m[3];
}

// Можно ли ответ класть в кэш как оболочку: только свой, успешный, без перенаправления, и это HTML.
function isCacheableHtml(res) {
  if (!res || !res.ok || res.type !== 'basic' || res.redirected) return false;
  return /text\/html/i.test((res.headers && res.headers.get('content-type')) || '');
}

// Нужно ли обслуживать запрос из кэша: только скрипты/стили/воркеры своего источника.
// Запросы к серверу (fetch/XHR, destination '') сюда не попадают никогда.
function isShellAssetRequest(method, origin, ownOrigin, destination) {
  return method === 'GET' && origin === ownOrigin && CACHED_DESTINATIONS.indexOf(destination) !== -1;
}

// ----------------------------------------------------------------------------- работа с кэшем (только в воркере)

function scopeUrl() {
  return self.registration.scope;
}

// Постоянный ключ HTML. Не адрес захода: в нём бывает `?code=` с кодом доступа.
function shellKey() {
  return new URL('__shell__', scopeUrl()).href;
}

// Кладёт оболочку в кэш целиком. Порядок важен: сначала файлы, потом HTML. Если оборвётся посередине
// (связь пропала), в кэше останется прежняя ЦЕЛАЯ версия, а не новый HTML без своих файлов.
async function syncShell(response) {
  var html = await response.clone().text();
  var urls = extractShellUrls(html, scopeUrl());
  var cache = await caches.open(CACHE);
  var missing = [];
  for (var j = 0; j < urls.length; j += 1) {
    if (!(await cache.match(urls[j]))) missing.push(urls[j]); // имя с хешем: тот же адрес — тот же файл
  }
  // Сначала скачиваем ВСЕ недостающие файлы, и только потом пишем в кэш: если хоть один не скачался, не записано
  // ничего (не остаётся «половины сборки»).
  var fetched = await Promise.all(missing.map(async function (u) {
    var r = await fetch(u, { cache: 'reload' });
    if (!r.ok) throw new Error('shell asset ' + u + ' → ' + r.status);
    return { url: u, response: r };
  }));
  for (var k = 0; k < fetched.length; k += 1) await cache.put(fetched[k].url, fetched[k].response);
  // Новый Response, а не присланный: у присланного внутри остаётся адрес захода (с `?code=`, если был).
  await cache.put(shellKey(), new Response(html, { headers: { 'content-type': 'text/html; charset=utf-8' } }));
  var keep = {};
  urls.forEach(function (u) { keep[u] = true; });
  var keys = await cache.keys();
  for (var i = 0; i < keys.length; i += 1) {
    if (keys[i].url !== shellKey() && !keep[keys[i].url]) await cache.delete(keys[i]); // файлы прошлых версий
  }
}

async function installShell() {
  var res = await fetch(scopeUrl(), { cache: 'reload' });
  if (!isCacheableHtml(res)) throw new Error('shell html → ' + res.status);
  await syncShell(res);
  await self.skipWaiting();
}

async function cacheFirst(request) {
  var cache = await caches.open(CACHE);
  var hit = await cache.match(request);
  if (hit) return hit;
  var res = await fetch(request);
  if (res.ok && res.type === 'basic') cache.put(request, res.clone()).catch(noop);
  return res;
}

// Что пришло в ответ на заход: наша оболочка, перенаправление (его надо отдать странице как есть, пусть
// браузер сам идёт по нему) или что-то чужое — страница входа в общественный Wi-Fi, заглушка прокси, ошибка
// сервера. «Наша» — это успешный свой HTML, в котором есть наши скрипты: у страницы входа Wi-Fi их нет, а
// статус 200 есть, поэтому одного статуса мало.
async function inspectNavigation(res) {
  if (res.type === 'opaqueredirect') return { res: res, shell: false, redirect: true };
  if (!isCacheableHtml(res)) return { res: res, shell: false, redirect: false };
  var html = await res.clone().text();
  return { res: res, shell: extractShellUrls(html, scopeUrl()).length > 0, redirect: false };
}

async function handleNavigation(event) {
  // Сеть стартует сразу (не после проверки кэша), а обновление кэша привязано к событию ДО первого await:
  // иначе, когда победит таймер, воркер мог бы уснуть, не дождавшись запоздавшего ответа.
  var network = fetch(event.request).then(inspectNavigation);
  event.waitUntil(network.then(function (r) {
    return r.shell ? syncShell(r.res.clone()) : null; // чужое в кэш не кладём
  }).catch(noop));

  var cache = await caches.open(CACHE);
  var cached = await cache.match(shellKey());
  if (!cached) return (await network).res; // первый заход: кэша ещё нет, ждём сеть как обычно

  var timeout = new Promise(function (resolve) { setTimeout(function () { resolve(null); }, NAV_TIMEOUT_MS); });
  try {
    var r = await Promise.race([network, timeout]);
    if (r && (r.shell || r.redirect)) return r.res;
    return cached; // сервер молчит, либо ответил не он (страница входа Wi-Fi, ошибка прокси) — открываем сохранённое
  } catch (e) {
    return cached; // сети нет совсем
  }
}

if (typeof self !== 'undefined' && typeof self.addEventListener === 'function' && typeof importScripts === 'function') {
  self.addEventListener('install', function (event) {
    event.waitUntil(installShell());
  });

  self.addEventListener('activate', function (event) {
    event.waitUntil((async function () {
      var names = await caches.keys();
      await Promise.all(names.filter(function (n) { return n.indexOf('logist-driver-') === 0 && n !== CACHE; })
        .map(function (n) { return caches.delete(n); }));
      await self.clients.claim();
    })());
  });

  self.addEventListener('fetch', function (event) {
    var req = event.request;
    var url = new URL(req.url);
    if (req.mode === 'navigate' && req.method === 'GET' && url.origin === self.location.origin) {
      event.respondWith(handleNavigation(event));
    } else if (isShellAssetRequest(req.method, url.origin, self.location.origin, req.destination)) {
      event.respondWith(cacheFirst(req));
    }
  });
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { extractShellUrls: extractShellUrls, isCacheableHtml: isCacheableHtml, isShellAssetRequest: isShellAssetRequest };
}
