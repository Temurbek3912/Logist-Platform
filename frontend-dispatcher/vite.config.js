import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// В Electron грузим index.html как файл (file://), поэтому base: './' —
// иначе абсолютные пути к ассетам (/assets/...) не разрешатся из file://.
export default defineConfig({
  plugins: [react()],
  base: './',
  server: {
    port: 5173,
  },
  build: {
    outDir: 'dist',
  },
});
