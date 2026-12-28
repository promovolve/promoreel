// The plugin: Cuelay's editor (../../cuelay, imported by path) built into Promoreel's static files.
import { appendFileSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import { defineConfig } from 'vitest/config';
import { cuelayPlugins } from '../../cuelay/vite.plugins.ts';

// Geolonia's package comes with these already inside it, so Vite can't see them to list them
const inlined = {
  name: 'inlined-licenses',
  writeBundle(o: { dir?: string }) {
    for (const name of ['papaparse', 'lru-cache']) {
      const dir = new URL(`./node_modules/${name}/`, import.meta.url);
      const file = readdirSync(dir).find(f => /^licen[cs]e/i.test(f))!;
      appendFileSync(`${o.dir}/licenses.md`, `\n## ${name}, in @geolonia/normalize-japanese-addresses\n\n${readFileSync(new URL(file, dir), 'utf8')}`);
    }
  },
};

export default defineConfig({
  plugins: [...cuelayPlugins(), inlined],
  base: '/static/design/',
  build: {
    outDir: '../src/promoreel/static/design',
    emptyOutDir: true,
    license: { fileName: 'licenses.md' }, // the bundled libraries' notices, served beside them
    rolldownOptions: {
      preserveEntrySignatures: 'exports-only', // widgets.js is imported for its playEntries
      input: {
        design: 'src/main.ts',
        map: 'src/map/main.ts', // the venue maps
        photo: 'src/photo.ts', // a store's photo on Settings → 店舗
        preview: 'src/preview.ts', // a message as the TV will show it, before it is sent
        qr: 'src/qr.ts', // the パスキー page's link as a QR, for a phone
        player: '../../cuelay/src/player/cuelay-video.ts',
        screen: 'src/screen/screen.ts', // the store screen page, served by /screen
        'screen-sw': 'src/screen/sw.ts', // its service worker, served by /screen-sw.js
        widgets: 'src/widgets/main.ts', // the 番組表's preview of a list with widgets
      },
      output: {
        entryFileNames: '[name].js',
        assetFileNames: a => (a.names.some(n => n.endsWith('.css')) ? 'design.css' : 'assets/[name]-[hash][extname]'),
      },
    },
  },
  // vitest serves the files it tests: Cuelay's (its wasm and fonts too) are outside this folder
  // (by its real path too: in a worktree ../../cuelay is a symlink, and Vite checks where it points)
  server: { fs: { allow: ['.', '../../cuelay', realpathSync(new URL('../../cuelay', import.meta.url))] } },
  test: { environment: 'node', onConsoleLog: log => !log.includes('Lit is in dev mode') },
});
