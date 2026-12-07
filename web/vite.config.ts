import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The API (FastAPI, api/main.py) runs on :8000; the dev server proxies to it.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8000" } },
});
