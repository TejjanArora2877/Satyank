// Turns a web problem's files into one HTML document. The same code runs in two places:
// the student's preview (bundled into the app) and the judge (bundled as web/web-build.js
// and run in headless Chromium), so a page is graded exactly as the student saw it.
//
// HTML problems: index.html's <link rel="stylesheet"> and <script src> that name files of the
// submission are replaced by their contents. React problems: every .js/.jsx/.ts/.tsx file is
// transpiled by Sucrase (JSX, TypeScript, imports -> require) into a small module system;
// React comes from the vendored bundle (web/react-vendor.js), and nothing else can be imported.
import { transform } from 'sucrase';

export const FRAME_PATH = 'web/frame.html';
export const VENDOR_PATH = 'web/react-vendor.js';
const BARE = new Set(['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', 'react/jsx-dev-runtime']);

export class BuildError extends Error {
  constructor(message, file, line) {
    super(file ? `${file}${line ? `, line ${line}` : ''}: ${message}` : message);
    this.name = 'BuildError';
    this.file = file || null;
    this.line = line || null;
  }
}

// Runs first in every page: reports errors and console output to the preview (the judge
// reads window.__satyank directly)
const PRELUDE = `<script data-satyank="prelude">(function(){
var log=window.__satyank={console:[],errors:[]};
function store(){var d={};return{getItem:function(k){k=String(k);return Object.prototype.hasOwnProperty.call(d,k)?d[k]:null},setItem:function(k,v){d[String(k)]=String(v)},removeItem:function(k){delete d[String(k)]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}}
['localStorage','sessionStorage'].forEach(function(n){try{window[n].length}catch(e){try{Object.defineProperty(window,n,{value:store(),configurable:true})}catch(e2){}}});
function send(kind,text){try{parent.postMessage({type:'satyank-console',kind:kind,text:String(text).slice(0,2000)},'*')}catch(e){}}
function fmt(a){return Array.prototype.map.call(a,function(x){if(typeof x==='string')return x;try{return JSON.stringify(x)}catch(e){return String(x)}}).join(' ')}
['log','info','warn','error'].forEach(function(k){var o=console[k];console[k]=function(){var t=fmt(arguments);if(log.console.length<500)log.console.push({kind:k,text:t});send(k,t);return o.apply(console,arguments)}});
window.addEventListener('error',function(e){var t=(e.error&&e.error.stack)||e.message||String(e);if(log.errors.length<100)log.errors.push(t);send('error',t)});
window.addEventListener('unhandledrejection',function(e){var r=e.reason;var t='Unhandled promise rejection: '+((r&&r.stack)||r);if(log.errors.length<100)log.errors.push(t);send('error',t)});
})();</script>`;

const escapeScript = (code) => code.replace(/<\/(script)/gi, '<\\/$1');
const escapeStyle = (css) => css.replace(/<\/(style)/gi, '<\\/$1');
const attr = (tag, name) => {
  const m = tag.match(new RegExp(`\\b${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+))`, 'i'));
  return m ? (m[1] ?? m[2] ?? m[3]) : null;
};
const local = (files, ref) => {
  if (!ref || /^[a-z][a-z0-9+.-]*:|^\/\//i.test(ref)) return null;
  const name = ref.replace(/^\.\//, '').replace(/^\//, '').split(/[?#]/)[0];
  return Object.prototype.hasOwnProperty.call(files, name) ? name : null;
};
const toBase64 = (text) => btoa(unescape(encodeURIComponent(text)));

function transpile(name, code) {
  const transforms = ['imports', 'jsx'];
  if (/\.tsx?$/i.test(name)) transforms.push('typescript');
  try {
    return transform(code, {
      transforms, filePath: name, jsxRuntime: 'automatic', production: true, preserveDynamicImport: false,
    }).code;
  } catch (err) {
    const loc = err.loc || {};
    throw new BuildError(String(err.message || err).replace(/\s*\(\d+:\d+\)$/, ''), name, loc.line);
  }
}

function resolveName(files, from, request) {
  if (BARE.has(request)) return request;
  if (!request.startsWith('.') && !request.startsWith('/')) {
    throw new BuildError(`“${request}” can’t be imported: only React and your own files can.`, from);
  }
  const parts = from.split('/').slice(0, -1);
  for (const seg of request.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') parts.pop(); else parts.push(seg);
  }
  const base = parts.join('/');
  for (const candidate of [base, `${base}.jsx`, `${base}.js`, `${base}.tsx`, `${base}.ts`, `${base}/index.jsx`, `${base}/index.js`]) {
    if (Object.prototype.hasOwnProperty.call(files, candidate)) return candidate;
  }
  throw new BuildError(`There’s no file “${request}” to import.`, from);
}

// Module scripts: each file defines a module; the entry is loaded last
function moduleScripts(files, entry) {
  const order = [];
  const seen = new Set();
  const visit = (name) => {
    if (seen.has(name) || BARE.has(name)) return;
    seen.add(name);
    const deps = [];
    let code;
    if (/\.css$/i.test(name)) {
      code = `var s=document.createElement('style');s.setAttribute('data-satyank-file',${JSON.stringify(name)});s.textContent=${JSON.stringify(files[name])};document.head.appendChild(s);`;
    } else if (/\.json$/i.test(name)) {
      try {
        code = `module.exports=${JSON.stringify(JSON.parse(files[name]))};`;
      } catch (err) {
        throw new BuildError(`isn’t valid JSON (${err.message})`, name);
      }
    } else {
      code = transpile(name, files[name]);
      // require("x") calls written by Sucrase (and by hand) name the modules this one needs
      code = code.replace(/\brequire\(\s*(['"])([^'"]+)\1\s*\)/g, (whole, q, request) => {
        const target = resolveName(files, name, request);
        deps.push(target);
        return `require(${JSON.stringify(target)})`;
      });
    }
    deps.forEach(visit);
    order.push({ name, code });
  };
  visit(entry);
  const runtime = `<script data-satyank="modules">(function(){var defs={},cache={},ext=window.__satyankModules||{};
window.__satyankDefine=function(n,f){defs[n]=f};
window.__satyankRequire=function req(n){if(Object.prototype.hasOwnProperty.call(ext,n))return ext[n];if(cache[n])return cache[n].exports;if(!defs[n])throw new Error('Module '+n+' is missing');var m=cache[n]={exports:{}};defs[n].call(m.exports,req,m,m.exports);return m.exports};})();</script>`;
  // The module's code starts on the wrapper's first line, so line numbers in errors match the file
  const defs = order.map(({ name, code }) => `<script data-satyank-file="${name}">__satyankDefine(${JSON.stringify(name)},function(require,module,exports){${escapeScript(code)}
});
//# sourceURL=${name}</script>`);
  return `${runtime}${defs.join('')}<script data-satyank="start">__satyankRequire(${JSON.stringify(entry)});</script>`;
}

function inlineHtml(files, html) {
  let out = html;
  // Stylesheets of the submission
  out = out.replace(/<link\b[^>]*>/gi, (tag) => {
    if (!/\brel\s*=\s*["']?stylesheet/i.test(tag)) return tag;
    const name = local(files, attr(tag, 'href'));
    return name ? `<style data-satyank-file="${name}">${escapeStyle(files[name])}</style>` : tag;
  });
  // Scripts of the submission (modules go through the module system)
  out = out.replace(/<script\b([^>]*)>\s*<\/script>/gi, (tag, attrs) => {
    const name = local(files, attr(attrs, 'src'));
    if (!name) return tag;
    if (/\btype\s*=\s*["']?module/i.test(attrs) || !/\.js$/i.test(name)) return moduleScripts(files, name);
    return `<script data-satyank-file="${name}">${escapeScript(files[name])}
//# sourceURL=${name}</script>`;
  });
  // Pictures that are files of the submission (SVG only: files are text)
  out = out.replace(/\b(src|href)\s*=\s*(["'])([^"']+\.svg)\2/gi, (whole, a, q, ref) => {
    const name = local(files, ref);
    return name ? `${a}=${q}data:image/svg+xml;base64,${toBase64(files[name])}${q}` : whole;
  });
  return out;
}

function withPrelude(html, head = '') {
  const inject = `${PRELUDE}${head}`;
  if (/<head\b[^>]*>/i.test(html)) return html.replace(/<head\b[^>]*>/i, (h) => `${h}${inject}`);
  if (/<html\b[^>]*>/i.test(html)) return html.replace(/<html\b[^>]*>/i, (h) => `${h}<head>${inject}</head>`);
  return `<!DOCTYPE html><html><head><meta charset="utf-8">${inject}</head><body>${html}</body></html>`;
}

const DEFAULT_HTML = '<!DOCTYPE html>\n<html lang="en">\n<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>\n<body>\n<div id="root"></div>\n</body>\n</html>\n';

export function cleanFiles(files) {
  if (!files || typeof files !== 'object') throw new BuildError('There are no files.');
  const out = {};
  for (const [name, text] of Object.entries(files)) {
    if (typeof text === 'string') out[name] = text.replace(/\r\n?/g, '\n');
  }
  return out;
}

// files: { name: text }; template: 'html' or 'react'; reactRuntime: the text of react-vendor.js
export function buildDocument(rawFiles, { template = 'html', reactRuntime = '' } = {}) {
  const files = cleanFiles(rawFiles);
  if (template === 'react') {
    if (!reactRuntime) throw new BuildError('React isn’t available here.');
    const entry = ['main.jsx', 'main.tsx', 'index.jsx', 'index.tsx', 'main.js', 'index.js'].find((n) => n in files);
    let names = files;
    let start = entry;
    if (!entry) {
      const app = ['App.jsx', 'App.tsx', 'App.js'].find((n) => n in files);
      if (!app) throw new BuildError('Add App.jsx: it is the component shown on the page.');
      names = { ...files, '__main.jsx': `import { createRoot } from 'react-dom/client';\nimport App from './${app.replace(/\.(jsx?|tsx?)$/, '')}';\ncreateRoot(document.getElementById('root')).render(<App />);\n` };
      start = '__main.jsx';
    }
    let shell = files['index.html'] || DEFAULT_HTML;
    // A Vite-style <script type="module" src="/src/main.jsx"> is replaced by the module system
    shell = shell.replace(/<script\b[^>]*\bsrc\s*=\s*["'][^"']*\.(jsx|tsx)["'][^>]*>\s*<\/script>/gi, '');
    shell = inlineHtml(names, shell);
    const scripts = moduleScripts(names, start);
    const vendor = `<script data-satyank="react">${escapeScript(reactRuntime)}</script>`;
    const doc = withPrelude(shell, vendor);
    return /<\/body>/i.test(doc) ? doc.replace(/<\/body>(?![\s\S]*<\/body>)/i, `${scripts}</body>`) : `${doc}${scripts}`;
  }
  if (files['index.html'] == null) {
    // No index.html: every stylesheet and script, in name order
    const css = Object.keys(files).filter((n) => /\.css$/i.test(n)).sort();
    const js = Object.keys(files).filter((n) => /\.js$/i.test(n)).sort();
    const body = js.map((n) => `<script src="${n}"></script>`).join('\n');
    const head = css.map((n) => `<link rel="stylesheet" href="${n}">`).join('\n');
    return withPrelude(inlineHtml(files, `<!DOCTYPE html><html><head><meta charset="utf-8">${head}</head><body>\n${body}\n</body></html>`));
  }
  return withPrelude(inlineHtml(files, files['index.html']));
}
