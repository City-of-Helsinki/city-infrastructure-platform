import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
// import eslint from "vite-plugin-eslint";

export default defineConfig(() => {
  return {
    build: {
      outDir: "build",
      assetsDir: "static",
    },
    // plugins: [react(), eslint()],
    plugins: [react()],
    css: {
      modules: {
        localsConvention: "camelCase",
        generateScopedName: "[local]_[hash:base64:2]",
      },
    },
    test: {
      globals: true,
      environment: "jsdom",
      // Newer Node versions (e.g. 26) define their own global localStorage, which is undefined without
      // --localstorage-file and hides the jsdom one. Turn it off in the test workers.
      execArgv: ["--no-experimental-webstorage"],
      setupFiles: "src/setupTests.js",
    },
  };
});
