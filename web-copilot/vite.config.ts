import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";
const RUNTIME_TARGET = process.env.VITE_RUNTIME_TARGET ?? "http://localhost:4000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      "/api/v1": {
        target: API_TARGET,
        changeOrigin: true,
      },
      "/api/copilotkit": {
        target: RUNTIME_TARGET,
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/copilotkit/, "/copilotkit"),
      },
    },
  },
});
