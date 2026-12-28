import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174, // не 5173 — чтобы можно было держать открытыми диспетчерский и клиентский сразу
  },
  build: {
    outDir: 'dist',
  },
});
