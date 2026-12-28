// Регистрация service worker (public/sw.js) — чтобы приложение открывалось без связи.
//
// Когда НЕ регистрируется (и это нормально, приложение работает как раньше):
//   * режим разработки (`vite dev`): воркер кэшировал бы устаревшие модули и мешал бы правкам;
//   * страница открыта не по https и не с localhost — браузер не даёт service worker вообще
//     (`navigator.serviceWorker` не существует). Для телефона водителя это значит: офлайн-открытие
//     работает только при https — а он нужен и для геолокации «Срочной АЗС».
// Ошибки регистрации глушатся: воркер — улучшение, а не условие работы приложения.

// try/catch вокруг обращений к import.meta.env: сборка Vite подставляет значения на месте, а другие
// окружения (тесты в Node, esbuild без define) оставляют их неопределёнными — тогда «не продакшен».
function isProduction() {
  try {
    return Boolean(import.meta.env.PROD);
  } catch (e) {
    return false;
  }
}

function baseUrl() {
  try {
    return import.meta.env.BASE_URL || '/';
  } catch (e) {
    return '/';
  }
}

export function registerServiceWorker() {
  if (!isProduction()) return;
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  // Сразу, а не после события `load`: оно ждёт ВСЕ подресурсы, в том числе шрифты Google, и при «связь есть, данных
  // нет» откладывается на минуты — воркер встал бы именно тогда, когда он нужнее всего. Конкуренции за канал почти
  // нет: воркер при установке берёт три файла (HTML, скрипт, стиль), которые страница уже скачала и которые лежат
  // в кэше браузера.
  navigator.serviceWorker.register(`${baseUrl()}sw.js`).catch(() => {});
}
