import { builtinModules } from 'node:module'
import { defineConfig } from 'vite'

// Independent main-process bundle. No React assets or desktop entry are built/loaded here.
export default defineConfig({
  publicDir: false,
  build: {
    outDir: 'dist-electron/xhs', emptyOutDir: true, target: 'node22', minify: false,
    lib: { entry: 'electron/standalone/main.ts', formats: ['cjs'], fileName: () => 'main.cjs' },
    rolldownOptions: {
      external: ['electron', 'electron-log/main', 'i18next', 'zod', ...builtinModules, ...builtinModules.map(name => `node:${name}`)],
      output: { chunkFileNames: '[name]-[hash].cjs' },
    },
  },
})
