import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Vite dev server: 5173
// FastAPI backend: :8000
// CopilotKit runtime server: :4000 (mounted at /copilotkit/*)
//
// 前端只面向 5173；后端 + runtime 通过代理转发。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api/chat": "http://localhost:8000",
      "/api/documents": "http://localhost:8000",
      "/api/traces": "http://localhost:8000",
      "/api/health": "http://localhost:8000",
      "/api/copilotkit": {
        target: "http://localhost:4000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/copilotkit/, ""),
      },
    },
  },
});
