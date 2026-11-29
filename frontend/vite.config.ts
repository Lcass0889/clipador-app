import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// Em desenvolvimento o painel roda em :5173 e encaminha /api para o backend FastAPI.
// A porta é fixa porque o backend só aceita escritas vindas de localhost:5173 (proteção contra CSRF).
// A variável CLIPADOR_API_URL troca o destino do proxy quando o backend roda em outro endereço.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "CLIPADOR_");
  return {
    plugins: [react()],
    server: {
      port: 5173,
      strictPort: true,
      proxy: {
        "/api": { target: env.CLIPADOR_API_URL || "http://127.0.0.1:8000", changeOrigin: false },
      },
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
    },
  };
});
