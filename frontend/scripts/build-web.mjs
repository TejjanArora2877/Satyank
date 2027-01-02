// Builds the two scripts web problems need into public/web/ (Vite copies them to dist/web/):
// react-vendor.js, inlined into React pages, and web-build.js, the page builder for the judge.
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const common = { bundle: true, format: 'iife', minify: true, legalComments: 'none', target: 'es2019',
  define: { 'process.env.NODE_ENV': '"production"' }, logLevel: 'warning' };
await build({ ...common, entryPoints: [path.join(root, 'src/web/react-vendor.js')], outfile: path.join(root, 'public/web/react-vendor.js') });
await build({ ...common, entryPoints: [path.join(root, 'src/web/judge-entry.js')], outfile: path.join(root, 'public/web/web-build.js') });
