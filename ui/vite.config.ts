import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The UI calls /api/... on its own origin; Vite forwards it to the backend.
// Change the target with API_URL=http://host:8000 npm run dev
const target = process.env.API_URL ?? "http://localhost:8000";
const proxy = { "/api": { target, changeOrigin: true } };

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, host: true, proxy },
  preview: { port: 4173, host: true, proxy },
});
