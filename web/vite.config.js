import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) return;
          if (id.includes("/react/") || id.includes("/react-dom/") || id.includes("/scheduler/") || id.includes("\\react\\") || id.includes("\\react-dom\\") || id.includes("\\scheduler\\")) {
            return "react-vendor";
          }
          if (id.includes("leaflet")) return "map";
          if (id.includes("lucide-react")) return "icons";
          if (id.includes("lodash")) return "lodash";
          if (id.includes("d3-") || id.includes("victory-vendor")) return "d3";
          if (id.includes("recharts")) return "charts";
        }
      }
    }
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./tests/setup.js"],
    include: ["tests/**/*.test.jsx"]
  }
});
