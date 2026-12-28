// CommonJS (.cjs) намеренно: preload-скрипты в sandboxed-режиме Electron
// надёжнее работают как CommonJS, даже когда весь остальной проект — ESM
// ("type": "module" в package.json).
const { contextBridge } = require('electron');

// Пока ничего специфичного для Electron не нужно — вся работа с API идёт
// через обычный fetch() из веб-кода (см. src/api.js). Мост оставлен как
// точка расширения: например, для доступа к серийному порту GPS-трекера
// или локальному хранилищу вне браузерного localStorage, если понадобится.
contextBridge.exposeInMainWorld('logistDesktop', {
  isElectron: true,
});
