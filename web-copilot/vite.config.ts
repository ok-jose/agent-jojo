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
      // 后端 FastAPI 实际路径在 /api/v1/* 下，前端为了简洁只用 /api/*
      // 用 rewrite 把 /api/* 转换成 /api/v1/* 再打到 :8000
      "/api/chat": {
        target: "http://localhost:8000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, "/api/v1"),
      },
      "/api/documents": {
        target: "http://localhost:8000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, "/api/v1"),
      },
      "/api/traces": {
        target: "http://localhost:8000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, "/api/v1"),
      },
      "/api/health": {
        target: "http://localhost:8000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, "/api/v1"),
      },
      // runtime server 期望 /copilotkit/* 路径，把 /api/copilotkit 剥成 /copilotkit
      "/api/copilotkit": {
        target: "http://localhost:4000",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/copilotkit/, "/copilotkit"),
      },
    },
  },
});
