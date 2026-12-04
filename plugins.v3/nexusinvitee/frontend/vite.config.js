import {defineConfig} from 'vite';
import vue from '@vitejs/plugin-vue';
import federation from '@originjs/vite-plugin-federation';

export default defineConfig({
  base: '/',
  plugins: [vue(), federation({
    name: 'nexusinvitee',
    filename: 'remoteEntry.js',
    exposes: {'./Page': './src/Page.vue', './Config': './src/Config.vue', './Dashboard': './src/Dashboard.vue'},
    shared: {vue: {requiredVersion: false, import: false, generate: false}},
  })],
  build: {target: 'esnext', outDir: '../dist/assets', assetsDir: '', emptyOutDir: true, rollupOptions: {input: './src/entry.js'}},
});
