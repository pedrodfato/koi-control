import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

// Em dev o Vite faz proxy de /api para a API local, então o navegador continua
// vendo uma origem só (sem CORS). Adicione http://localhost:5173 em KOI_ALLOWED_ORIGINS.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true },
    },
  },
  build: { sourcemap: false, assetsInlineLimit: 0 },
});
