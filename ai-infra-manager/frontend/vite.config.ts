import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

// The dashboard only talks to the read-only backend (backend/main.py, port 8000).
// It never calls AWS or Kubernetes: every change goes through the backend's guarded path.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  server: {
    port: 5173,
    host: "127.0.0.1",
    // files are edited from Windows on /mnt/d: inotify does not see those writes inside WSL
    watch: { usePolling: true, interval: 1000 },
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
    },
  },
});
