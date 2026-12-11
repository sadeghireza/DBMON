import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/** The phone app is its own small build, served under /m/. */
export default defineConfig({
  root: "m",
  base: "/m/",
  publicDir: "../public/m",
  plugins: [react()],
  build: {
    outDir: "../dist/m",
    emptyOutDir: true,
    rollupOptions: {
      input: "m/index.html",
    },
  },
});
