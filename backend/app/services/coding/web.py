"""Web problems (M9): pages written in HTML, CSS and JavaScript, or in React, graded in
headless Chromium.

The page is built by the same JavaScript builder the student's preview uses
(frontend/src/web/build.js, bundled as web/web-build.js) and runs in the same sandboxed frame
page (web/frame.html, no same-origin, a Content-Security-Policy with no network), so a page
is graded exactly as the student saw it. Every request is answered from memory: the grader's
pages and nothing else. Each test gets a fresh browser context, so tests don't share state.

A test is a JSON spec:
    {"viewport": {"width": 1280, "height": 800},          optional
     "steps": [{"do": "click", "selector": "#add"},
               {"expect": "text", "selector": "h1", "equals": "Hello"}, ...],
     "script": "test('adds', async () => { ... expect(x).toBe(1) })"}   optional
Steps act like a person (Playwright clicks and typing); "script" tests use a small
test/expect API with helpers ($, $$, click, type, text, style, sleep, waitFor).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.app.config import BASE_DIR, settings
from backend.app.services.coding import judge as J

LANGUAGES = ("html", "react")
TEMPLATE = {"html": "html", "react": "react"}
ORIGIN = "http://satyank.invalid"
MAX_FILES = 16
FILE_NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}$")
EXTENSIONS = (".html", ".htm", ".css", ".js", ".jsx", ".ts", ".tsx", ".json", ".svg", ".txt", ".md")
SINGLE_FILE = {"html": "index.html", "react": "App.jsx"}

# The frame page's policy: scripts and styles of the page itself, pictures and fonts as data,
# and no network at all (no fetch, WebSocket, remote pictures, forms posting anywhere)
FRAME_CSP = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
             "img-src data: blob:; font-src data:; media-src data: blob:; base-uri 'none'; "
             "form-action 'none'; frame-ancestors 'self'")

HOST_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style></head><body>
<script src="/web-build.js"></script>
<script>
window.__build=function(files,template,react){try{return{html:SatyankWeb.buildDocument(files,{template:template,reactRuntime:react})}}
catch(e){return{error:String(e&&e.message||e)}}};
window.__load=function(html){return new Promise(function(res){
  var f=document.createElement('iframe');f.id='app';f.setAttribute('sandbox','allow-scripts allow-forms');
  addEventListener('message',function on(e){if(e.source===f.contentWindow&&e.data&&e.data.type==='satyank-frame-ready'){
    removeEventListener('message',on);f.contentWindow.postMessage({type:'satyank-doc',html:html},'*');res(true);}});
  f.src='/frame.html';document.body.appendChild(f);});};
</script></body></html>"""


class SpecError(ValueError):
    pass


# ─── The runtime files ───────────────────────────────────────────────────────

def runtime_dir() -> Path:
    """dist/web after a frontend build, else public/web (development)."""
    for folder in (BASE_DIR / "frontend" / "dist" / "web", BASE_DIR / "frontend" / "public" / "web"):
        if (folder / "web-build.js").is_file() and (folder / "react-vendor.js").is_file():
            return folder
    raise FileNotFoundError("the web runtime isn't built: run npm run build in frontend/")


def _runtime() -> Dict[str, str]:
    folder = runtime_dir()
    return {name: (folder / name).read_text(encoding="utf-8") for name in ("web-build.js", "react-vendor.js", "frame.html")}


def _chromium() -> Tuple[Optional[str], Optional[str]]:
    """(path to Chromium, None) or (None, why it can't be used)."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return None, "Playwright isn't installed (pip install -r requirements.txt)"
    try:
        path = _chromium_path()
    except Exception as exc:  # noqa: BLE001
        return None, f"Chromium can't be found ({exc})"
    if not path or not Path(path).is_file():
        return None, "Chromium isn't installed: run python -m playwright install chromium"
    return path, None


_PATH_CACHE: Dict[str, str] = {}


def _chromium_path() -> str:
    """Where Playwright's Chromium is. Asked in a thread of its own: Playwright's sync API
    refuses to run in a thread that has an event loop."""
    if "path" not in _PATH_CACHE:
        from concurrent.futures import ThreadPoolExecutor

        def ask() -> str:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                return p.chromium.executable_path

        with ThreadPoolExecutor(max_workers=1) as pool:
            _PATH_CACHE["path"] = pool.submit(ask).result(timeout=60)
    return _PATH_CACHE["path"]


def availability() -> Optional[str]:
    try:
        runtime_dir()
    except FileNotFoundError as exc:
        return str(exc)
    return _chromium()[1]


def versions() -> Dict[str, str]:
    import importlib.metadata as md
    out = {"playwright": md.version("playwright")}
    path, _ = _chromium()
    if path:
        m = re.search(r"chromium[-_](?:headless_shell-)?(\d+)", path.replace("\\", "/"))
        out["chromium"] = f"build {m.group(1)}" if m else Path(path).parent.name
    try:
        folder = runtime_dir()
        digest = hashlib.sha256()
        for name in ("web-build.js", "react-vendor.js", "frame.html"):
            digest.update((folder / name).read_bytes())
        out["web_runtime"] = digest.hexdigest()[:16]
    except FileNotFoundError:
        pass
    return out


# ─── Files of a submission ───────────────────────────────────────────────────

def parse_files(source: str, language: str) -> Dict[str, str]:
    """The submission's files. A source that isn't a JSON bundle ({"files": {...}}) is one
    file: index.html for HTML, App.jsx for React (a teacher's upload of a single file)."""
    text = source.lstrip("\ufeff")
    data = None
    if text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if not (isinstance(data, dict) and isinstance(data.get("files"), dict)):
        return {SINGLE_FILE.get(language, "index.html"): text}
    files = data["files"]
    if not files:
        raise J.SourceProblem("There are no files.")
    if len(files) > MAX_FILES:
        raise J.SourceProblem(f"A page can have up to {MAX_FILES} files.")
    out = {}
    for name, body in files.items():
        if not isinstance(name, str) or not FILE_NAME.match(name) or not name.lower().endswith(EXTENSIONS):
            raise J.SourceProblem(f"“{name}” can't be a file name here (letters, digits, - _ . and a web file type).")
        if not isinstance(body, str):
            raise J.SourceProblem(f"{name} isn't text.")
        out[name] = body
    return out


def bundle(files: Dict[str, str]) -> str:
    return json.dumps({"files": files}, ensure_ascii=False, sort_keys=True)


def flatten(source: str, language: str) -> str:
    """The files one after another, each under a comment naming it (similarity, reading)."""
    try:
        files = parse_files(source, language)
    except J.SourceProblem:
        return source
    if len(files) == 1:
        return next(iter(files.values()))
    return "\n".join(f"/* ── {name} ── */\n{body}" for name, body in sorted(files.items()))


# ─── Test specs ──────────────────────────────────────────────────────────────

ACTIONS = {"click", "fill", "press", "select", "check", "uncheck", "hover", "wait"}
EXPECTS = {"exists", "missing", "visible", "hidden", "count", "text", "value", "attribute", "style", "class",
           "no_errors", "console"}
COMPARE = ("equals", "contains", "matches")


def _str(step: dict, key: str, required: bool = True, limit: int = 2000) -> Optional[str]:
    value = step.get(key)
    if value is None:
        if required:
            raise SpecError(f"needs “{key}”")
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise SpecError(f"“{key}” must be text (up to {limit} characters)")
    return value


def validate_spec(text: str) -> Dict[str, Any]:
    """The test spec as a dict; SpecError says what's wrong, in words a teacher can act on."""
    try:
        spec = json.loads(text)
    except ValueError as exc:
        raise SpecError(f"isn't valid JSON ({exc})") from exc
    if not isinstance(spec, dict):
        raise SpecError("must be a JSON object with steps or a script")
    unknown = set(spec) - {"viewport", "steps", "script", "description"}
    if unknown:
        raise SpecError(f"has unknown keys: {', '.join(sorted(unknown))}")
    steps, script = spec.get("steps") or [], spec.get("script")
    if not isinstance(steps, list) or len(steps) > 200:
        raise SpecError("steps must be a list (up to 200)")
    if script is not None and (not isinstance(script, str) or len(script) > 100_000):
        raise SpecError("the script must be text (up to 100,000 characters)")
    if not steps and not (script or "").strip():
        raise SpecError("needs steps, a script or both")
    vp = spec.get("viewport")
    if vp is not None:
        if not (isinstance(vp, dict) and all(isinstance(vp.get(k), int) for k in ("width", "height"))
                and 200 <= vp["width"] <= 3840 and 200 <= vp["height"] <= 2160):
            raise SpecError("viewport must be {\"width\": 200–3840, \"height\": 200–2160}")
    for i, step in enumerate(steps, 1):
        where = f"step {i}"
        if not isinstance(step, dict) or ("do" in step) == ("expect" in step):
            raise SpecError(f"{where} needs either “do” or “expect”")
        try:
            if "do" in step:
                action = step["do"]
                if action not in ACTIONS:
                    raise SpecError(f"“{action}” isn't an action ({', '.join(sorted(ACTIONS))})")
                if action == "wait":
                    ms = step.get("ms")
                    if not isinstance(ms, int) or not 0 <= ms <= 5000:
                        raise SpecError("wait needs “ms” between 0 and 5000")
                    continue
                if action == "press":
                    _str(step, "key", limit=40)
                    _str(step, "selector", required=False)
                    continue
                _str(step, "selector")
                if action in ("fill", "select"):
                    _str(step, "text" if action == "fill" else "value", limit=10_000)
            else:
                kind = step["expect"]
                if kind not in EXPECTS:
                    raise SpecError(f"“{kind}” isn't a check ({', '.join(sorted(EXPECTS))})")
                if kind not in ("no_errors", "console"):
                    _str(step, "selector")
                if kind == "count":
                    if not any(isinstance(step.get(k), int) for k in ("equals", "min", "max")):
                        raise SpecError("count needs “equals”, “min” or “max” (a whole number)")
                elif kind in ("text", "value", "console"):
                    if sum(k in step for k in COMPARE) != 1:
                        raise SpecError(f"{kind} needs one of equals, contains or matches")
                elif kind == "attribute":
                    _str(step, "name", limit=100)
                    if sum(k in step for k in COMPARE) > 1:
                        raise SpecError("attribute takes at most one of equals, contains or matches")
                elif kind == "style":
                    _str(step, "property", limit=100)
                    _str(step, "equals", limit=500)
                elif kind == "class":
                    _str(step, "name", limit=100)
                if "matches" in step:
                    try:
                        re.compile(step["matches"])
                    except (re.error, TypeError) as exc:
                        raise SpecError(f"“matches” isn't a valid pattern ({exc})") from exc
                timeout = step.get("timeout_ms")
                if timeout is not None and (not isinstance(timeout, int) or not 0 <= timeout <= 10_000):
                    raise SpecError("timeout_ms must be between 0 and 10000")
        except SpecError as exc:
            raise SpecError(f"{where}: {exc}") from None
    return spec


# ─── In the page ─────────────────────────────────────────────────────────────

CHECK_JS = r"""(s) => {
  const all = s.selector ? Array.from(document.querySelectorAll(s.selector)) : [];
  const el = all[0];
  const shown = (e) => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)
    && getComputedStyle(e).visibility !== 'hidden';
  const norm = (v) => String(v == null ? '' : v).replace(/\s+/g, ' ').trim();
  const fold = (v) => (s.case_sensitive === false ? v.toLowerCase() : v);
  const cmp = (actual) => {
    const a = fold(norm(actual));
    if ('equals' in s) return a === fold(norm(s.equals));
    if ('contains' in s) return a.includes(fold(norm(s.contains)));
    if ('matches' in s) return new RegExp(s.matches, s.case_sensitive === false ? 'i' : '').test(norm(actual));
    return true;
  };
  const log = window.__satyank || { console: [], errors: [] };
  switch (s.expect) {
    case 'exists': return { ok: !!el, actual: all.length };
    case 'missing': return { ok: !el, actual: all.length };
    case 'visible': return { ok: shown(el), actual: el ? 'hidden' : 'missing' };
    case 'hidden': return { ok: !shown(el), actual: 'visible' };
    case 'count': {
      const n = all.length;
      const ok = ('equals' in s ? n === s.equals : true) && ('min' in s ? n >= s.min : true) && ('max' in s ? n <= s.max : true);
      return { ok, actual: n };
    }
    case 'text': return el ? { ok: cmp(el.innerText), actual: norm(el.innerText).slice(0, 300) } : { ok: false, missing: true };
    case 'value': return el ? { ok: cmp(el.value), actual: norm(el.value).slice(0, 300) } : { ok: false, missing: true };
    case 'attribute': {
      if (!el) return { ok: false, missing: true };
      const v = el.getAttribute(s.name);
      if (!('equals' in s || 'contains' in s || 'matches' in s)) return { ok: v !== null, actual: v };
      return { ok: v !== null && cmp(v), actual: v };
    }
    case 'class': return el ? { ok: el.classList.contains(s.name), actual: el.className } : { ok: false, missing: true };
    case 'style': {
      if (!el) return { ok: false, missing: true };
      const actual = getComputedStyle(el).getPropertyValue(s.property).trim();
      const probe = document.createElement(el.tagName);
      probe.style.cssText = 'position:absolute;left:-99999px;top:0';
      probe.style.setProperty(s.property, s.equals);
      (el.parentNode || document.body).appendChild(probe);
      const expected = getComputedStyle(probe).getPropertyValue(s.property).trim();
      probe.remove();
      return { ok: actual === expected || norm(actual) === norm(s.equals), actual, expected };
    }
    case 'no_errors': return { ok: log.errors.length === 0, actual: log.errors.slice(0, 3).join('\n') };
    case 'console': return { ok: log.console.some((m) => cmp(m.text)), actual: log.console.slice(-5).map((m) => m.text).join('\n') };
  }
  return { ok: false, actual: 'unknown check' };
}"""

SCRIPT_JS = r"""async ({ src, timeout }) => {
  class Fail extends Error {}
  const tests = [];
  const test = (name, fn) => { tests.push({ name: String(name), fn }); };
  const show = (v) => { try { return JSON.stringify(v); } catch (e) { return String(v); } };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const need = (sel) => { const e = typeof sel === 'string' ? $(sel) : sel; if (!e) throw new Fail(`nothing matches ${sel}`); return e; };
  const click = async (sel) => { need(sel).click(); await sleep(0); };
  const type = async (sel, text) => {
    const e = need(sel); e.focus();
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(e), 'value');
    if (setter && setter.set) setter.set.call(e, text); else e.value = text;
    e.dispatchEvent(new Event('input', { bubbles: true }));
    e.dispatchEvent(new Event('change', { bubbles: true }));
    await sleep(0);
  };
  const text = (sel) => (need(sel).innerText || '').replace(/\s+/g, ' ').trim();
  const style = (sel, prop) => getComputedStyle(need(sel)).getPropertyValue(prop).trim();
  const waitFor = async (fn, ms = 2000) => {
    const end = Date.now() + ms; let last = null;
    while (Date.now() < end) {
      try { const v = await fn(); if (v !== false && v !== undefined && v !== null) return v; } catch (e) { last = e; }
      await sleep(25);
    }
    throw last || new Fail(`still not true after ${ms} ms`);
  };
  const expect = (actual) => {
    const check = (ok, msg) => { if (!ok) throw new Fail(msg); };
    const m = {
      toBe: (e) => check(Object.is(actual, e), `expected ${show(e)}, got ${show(actual)}`),
      toEqual: (e) => check(show(actual) === show(e), `expected ${show(e)}, got ${show(actual)}`),
      toContain: (e) => check(actual != null && actual.includes(e), `expected ${show(actual)} to contain ${show(e)}`),
      toMatch: (re) => check(new RegExp(re).test(String(actual)), `expected ${show(actual)} to match ${re}`),
      toBeTruthy: () => check(!!actual, `expected a true value, got ${show(actual)}`),
      toBeFalsy: () => check(!actual, `expected a false value, got ${show(actual)}`),
      toBeGreaterThan: (n) => check(actual > n, `expected more than ${n}, got ${show(actual)}`),
      toBeLessThan: (n) => check(actual < n, `expected less than ${n}, got ${show(actual)}`),
      toHaveLength: (n) => check(actual != null && actual.length === n, `expected length ${n}, got ${actual == null ? 'nothing' : actual.length}`),
    };
    m.not = {
      toBe: (e) => check(!Object.is(actual, e), `expected anything but ${show(e)}`),
      toEqual: (e) => check(show(actual) !== show(e), `expected anything but ${show(e)}`),
      toContain: (e) => check(actual == null || !actual.includes(e), `expected ${show(actual)} not to contain ${show(e)}`),
      toMatch: (re) => check(!new RegExp(re).test(String(actual)), `expected ${show(actual)} not to match ${re}`),
      toBeTruthy: () => check(!actual, `expected a false value, got ${show(actual)}`),
    };
    return m;
  };
  try {
    new Function('test', 'expect', '$', '$$', 'click', 'type', 'text', 'style', 'sleep', 'waitFor', src)(
      test, expect, $, $$, click, type, text, style, sleep, waitFor);
  } catch (e) {
    return [{ name: 'test script', ok: false, setup: true, message: `The test script has an error: ${e && e.message}` }];
  }
  const results = [];
  for (const t of tests) {
    try {
      await Promise.race([Promise.resolve().then(t.fn), sleep(timeout).then(() => { throw new Fail(`took longer than ${timeout} ms`); })]);
      results.push({ name: t.name, ok: true });
    } catch (e) {
      results.push({ name: t.name, ok: false, message: e instanceof Fail ? e.message : String((e && e.message) || e) });
    }
  }
  return results;
}"""


def _describe(step: dict) -> str:
    sel = step.get("selector")
    kind = step["expect"]
    what = f"“{sel}”" if sel else "the page"
    target = next((f"{k} {json.dumps(step[k], ensure_ascii=False)}" for k in COMPARE if k in step), "")
    return {
        "exists": f"{what} should exist",
        "missing": f"{what} shouldn't exist",
        "visible": f"{what} should be visible",
        "hidden": f"{what} should be hidden",
        "count": f"the number of {what} should be " + ", ".join(
            f"{k} {step[k]}" for k in ("equals", "min", "max") if k in step).replace("equals ", ""),
        "text": f"the text of {what} should {target}".replace("should equals", "should be"),
        "value": f"the value of {what} should {target}".replace("should equals", "should be"),
        "attribute": f"{what}'s {step.get('name')} attribute " + (f"should {target}".replace("should equals", "should be") if target else "should be set"),
        "style": f"{what}'s {step.get('property')} should be {step.get('equals')}",
        "class": f"{what} should have the class {step.get('name')}",
        "no_errors": "the page shouldn't have errors",
        "console": f"the console should show something that {target}".replace("that equals", "is"),
    }[kind]


def _failure(step: dict, result: dict) -> str:
    label = step.get("label") or _describe(step)
    if result.get("missing"):
        return f"{label[:1].upper()}{label[1:]}, but nothing matches “{step.get('selector')}”."
    actual = result.get("actual")
    shown = "" if actual in (None, "") else f" It was {json.dumps(actual, ensure_ascii=False)[:300]}."
    return f"{label[:1].upper()}{label[1:]}.{shown}"


async def _settle(frame) -> None:
    """Waits for the document to load and two animation frames (React renders after mount)."""
    await frame.wait_for_function("document.readyState === 'complete'", timeout=0)
    await frame.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


async def _run_steps(page, frame, steps: List[dict]) -> Tuple[bool, str]:
    for i, step in enumerate(steps, 1):
        if "do" in step:
            action = step["do"]
            if action == "wait":
                await asyncio.sleep(step["ms"] / 1000)
                continue
            if action == "press":
                target = frame.locator(step["selector"]).first if step.get("selector") else None
                await (target.press(step["key"]) if target else page.keyboard.press(step["key"]))
                continue
            loc = frame.locator(step["selector"]).first
            if not await loc.count():
                # Give a page that renders later a moment before saying it's missing
                try:
                    await loc.wait_for(state="attached", timeout=2000)
                except Exception:  # noqa: BLE001
                    return False, f"Step {i}: nothing matches “{step['selector']}” to {action}."
            try:
                if action == "click":
                    await loc.click(timeout=3000)
                elif action == "fill":
                    await loc.fill(step["text"], timeout=3000)
                elif action == "select":
                    await loc.select_option(step["value"], timeout=3000)
                elif action == "check":
                    await loc.check(timeout=3000)
                elif action == "uncheck":
                    await loc.uncheck(timeout=3000)
                elif action == "hover":
                    await loc.hover(timeout=3000)
            except Exception as exc:  # noqa: BLE001 — a person couldn't do it either
                first = str(exc).splitlines()[0][:200]
                return False, f"Step {i}: couldn't {action} “{step['selector']}” ({first})."
            await asyncio.sleep(0)
            continue
        deadline = time.monotonic() + (step.get("timeout_ms", 2000) / 1000)
        while True:
            result = await frame.evaluate(CHECK_JS, step)
            if result.get("ok"):
                break
            if time.monotonic() >= deadline:
                return False, f"Step {i}: {_failure(step, result)}"
            await asyncio.sleep(0.05)
    return True, ""


async def _page_log(frame) -> Dict[str, List]:
    try:
        return await asyncio.wait_for(frame.evaluate("() => window.__satyank || {console: [], errors: []}"), 2)
    except Exception:  # noqa: BLE001
        return {"console": [], "errors": []}


def _excerpt(lines: List[str], limit: int = J.EXCERPT_BYTES) -> str:
    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit] + "\n…"


async def _one_test(browser, routes, doc: str, spec: dict, name: str, group: str, timeout_s: float) -> J.TestResult:
    started = time.perf_counter()
    vp = spec.get("viewport") or {"width": 1280, "height": 800}
    context = await browser.new_context(viewport=vp, locale="en-US", timezone_id="UTC", service_workers="block",
                                        reduced_motion="reduce", accept_downloads=False)
    crashed = []
    try:
        await context.route("**/*", routes)
        page = await context.new_page()
        page.on("crash", lambda *_: crashed.append(True))
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))

        async def body():
            await page.goto(f"{ORIGIN}/host.html")
            await page.evaluate("h => window.__load(h)", doc)
            frame = None
            for _ in range(200):
                frame = next((f for f in page.frames if f != page.main_frame), None)
                if frame:
                    break
                await asyncio.sleep(0.01)
            await _settle(frame)
            ok, message, score = True, "", 1.0
            if spec.get("steps"):
                ok, message = await _run_steps(page, frame, spec["steps"])
                score = 1.0 if ok else 0.0
            if ok and spec.get("script"):
                per_test = max(500, int(timeout_s * 1000) - 500)
                results = await frame.evaluate(SCRIPT_JS, {"src": spec["script"], "timeout": per_test})
                passed = sum(1 for r in results if r["ok"])
                total = max(1, len(results))
                score = passed / total if results else 0.0
                failed = [r for r in results if not r["ok"]]
                ok = not failed and bool(results)
                if not results:
                    message = "The test script defines no tests."
                elif failed:
                    message = f"{passed} of {len(results)} checks passed. " + " ".join(
                        f"{r['name']}: {r['message']}" for r in failed[:3])
            log = await _page_log(frame)
            return ok, message, score, log

        try:
            ok, message, score, log = await asyncio.wait_for(body(), timeout_s)
        except asyncio.TimeoutError:
            took = int((time.perf_counter() - started) * 1000)
            return J.TestResult(name=name, group=group, verdict="TLE", runs=1, cpu_ms=took, wall_ms=took,
                                message=f"The page didn't finish within {timeout_s:g} s: it may be stuck in a loop.")
        except Exception as exc:  # noqa: BLE001
            if crashed or "crash" in str(exc).lower():
                return J.TestResult(name=name, group=group, verdict="RE", runs=1,
                                    message="The page crashed (it may have used too much memory).")
            raise
        errors = [str(e) for e in log.get("errors", [])]
        console = [f"[{m.get('kind')}] {m.get('text')}" for m in log.get("console", [])]
        if not ok and errors:
            message = f"{message} The page had an error: {errors[0].splitlines()[0][:300]}"
        took = int((time.perf_counter() - started) * 1000)
        # A browser test has no CPU time of its own: the time shown is the whole test's
        return J.TestResult(name=name, group=group, verdict="AC" if ok else "WA", score=round(score, 6), runs=1,
                            cpu_ms=took, wall_ms=took, message=message.strip(),
                            stdout=_excerpt(console), stderr=_excerpt(errors))
    finally:
        try:
            await asyncio.wait_for(context.close(), 10)
        except Exception:  # noqa: BLE001
            pass


async def _judge_async(files: Dict[str, str], template: str, tests: List[Tuple[J.TestCase, dict]],
                       groups: List[J.TestGroup], judgment: J.Judgment, timeout_s: float, memory_mb: int,
                       progress: Optional[Callable[[int, int], None]]) -> None:
    from playwright.async_api import async_playwright

    runtime = _runtime()
    pages = {
        "/host.html": (HOST_HTML, "text/html", {}),
        "/frame.html": (runtime["frame.html"], "text/html", {"Content-Security-Policy": FRAME_CSP}),
        "/web-build.js": (runtime["web-build.js"], "text/javascript", {}),
    }

    async def routes(route):
        url = route.request.url
        path = url[len(ORIGIN):].split("?")[0] if url.startswith(ORIGIN + "/") else None
        if path in pages:
            body, ctype, headers = pages[path]
            return await route.fulfill(body=body, content_type=ctype, headers=headers)
        await route.abort("blockedbyclient")

    group_by_name = {g.name: g for g in groups}
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(
                headless=True, chromium_sandbox=not settings.CODE_WEB_ALLOW_UNSANDBOXED_CHROMIUM,
                # Nothing reaches a network: requests not answered from memory go to a dead proxy
                proxy={"server": "http://127.0.0.1:9"},
                args=[f"--js-flags=--max-old-space-size={max(64, memory_mb)}", "--disable-extensions",
                      "--disable-background-networking", "--no-first-run", "--mute-audio"])
        except Exception as exc:  # noqa: BLE001
            raise J.JudgeError(f"Chromium couldn't start ({str(exc).splitlines()[0][:300]}). If this server can't "
                               "give Chromium its sandbox, see CODE_WEB_ALLOW_UNSANDBOXED_CHROMIUM.") from exc
        try:
            builder = await browser.new_context()
            await builder.route("**/*", routes)
            bpage = await builder.new_page()
            await bpage.goto(f"{ORIGIN}/host.html")
            built = await bpage.evaluate("([f, t, r]) => window.__build(f, t, r)",
                                         [files, template, runtime["react-vendor.js"]])
            await builder.close()
            if built.get("error"):
                judgment.verdict = "CE"
                judgment.compile_output = built["error"]
                return
            doc = built["html"]
            failed_groups = set()
            for index, (case, spec) in enumerate(tests):
                group = group_by_name[case.group]
                if group.scoring == "all_or_nothing" and group.name in failed_groups:
                    judgment.tests.append(J.TestResult(name=case.name, group=case.group, verdict="SK",
                                                       message="Not run: an earlier test in this group failed."))
                else:
                    try:
                        result = await _one_test(browser, routes, doc, spec, case.name, case.group, timeout_s)
                    except Exception as exc:  # noqa: BLE001 — the grader failed, not the student
                        result = J.TestResult(name=case.name, group=case.group, verdict="IE", runs=1,
                                              message=f"The grader failed on this test ({str(exc).splitlines()[0][:300]}).")
                    judgment.tests.append(result)
                    if result.verdict != "AC":
                        failed_groups.add(group.name)
                if progress:
                    progress(index + 1, len(tests))
        finally:
            try:
                await asyncio.wait_for(browser.close(), 20)
            except Exception:  # noqa: BLE001
                pass


def judge(source: bytes, language: str, tests: List[J.TestCase], groups: List[J.TestGroup], time_limit_ms: int,
          memory_mb: int, progress: Optional[Callable[[int, int], None]] = None) -> J.Judgment:
    """Grades a web submission on tests whose input files hold JSON specs."""
    started = time.perf_counter()
    reason = availability()
    if reason:
        raise J.LanguageUnavailable(reason)
    timeout_s = min(time_limit_ms, settings.CODE_WEB_TEST_TIMEOUT_MS) / 1000
    judgment = J.Judgment(verdict="IE", language=language, toolchain=versions(), sandbox="chromium",
                          host=J._host(), max_score=sum(g.points for g in groups),
                          limits={"time_ms": int(timeout_s * 1000), "memory_mb": memory_mb})
    try:
        files = parse_files(J.decode_source(source), language)
    except J.SourceProblem as exc:
        judgment.verdict, judgment.compile_output = "CE", str(exc)
        return judgment
    specs = []
    for case in tests:
        try:
            specs.append((case, validate_spec(Path(case.input_path).read_text(encoding="utf-8"))))
        except (OSError, SpecError) as exc:
            raise J.JudgeError(f"Test {case.name} isn't a valid web test: {exc}") from exc
    asyncio.run(_judge_async(files, TEMPLATE.get(language, "html"), specs, groups, judgment, timeout_s, memory_mb,
                             progress))
    if judgment.verdict != "CE":
        J._score(judgment, groups)
    judgment.duration_ms = int((time.perf_counter() - started) * 1000)
    return judgment
