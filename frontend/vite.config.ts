import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const api = process.env.SHIPPILOT_API ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": api } },
  preview: { port: 4173, proxy: { "/api": api } },
});
