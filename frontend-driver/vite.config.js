import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5175, // 5173 — диспетчер, 5174 — клиент; все три можно держать запущенными сразу
  },
  build: {
    outDir: 'dist',
  },
});
