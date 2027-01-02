"""The desktop app's own pages: starting up, moving the data, and the first-start choice.

They are shown before any Satyank (here, in a classroom or at the school) has been opened,
so they can't use the interface's files. Colours follow frontend/src/index.css. The top strip
is the title bar: it drags the window and has a close button.
"""
from __future__ import annotations

import json
from html import escape
from typing import Sequence

_STYLE = """
  :root { --ground: #f5f6f8; --card: #fff; --ink: #111827; --soft: #4b5563; --line: #cdd2db; --accent: #2b50d8;
          --accent-hover: #2344b8; --link: #2b50d8; --danger: #b42318; --danger-bg: #fdecea; color-scheme: light; }
  @media (prefers-color-scheme: dark) {
    :root { --ground: #151923; --card: #1d2230; --ink: #e9ebf1; --soft: #bcc1cc; --line: #434b60; --accent: #3a5fe0;
            --accent-hover: #4a6eea; --link: #9db2ff; --danger: #ffb4ab; --danger-bg: #3a1f22; color-scheme: dark; }
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body { display: grid; grid-template-rows: 48px 1fr; background: var(--ground); color: var(--ink);
         font: 15px/1.5 'Segoe UI', system-ui, sans-serif; }
  header { display: flex; justify-content: flex-end; app-region: drag; }
  header button { width: 46px; border: 0; background: none; color: inherit; cursor: default;
         font: 10px 'Segoe Fluent Icons', 'Segoe MDL2 Assets'; app-region: close; }
  header button:hover { background: #c42b1c; color: #fff; }
  main { align-self: center; justify-self: center; width: min(520px, 100% - 48px); padding-bottom: 48px; }
  h1 { font-size: 22px; line-height: 1.3; margin: 0 0 6px; }
  p { margin: 0; color: var(--soft); text-wrap: pretty; }
  ::placeholder { color: var(--soft); opacity: 1; }
  button, input { font: inherit; }
  :focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
  .go { min-height: 40px; border: 0; border-radius: 9px; padding: 0 18px; font-weight: 600; background: var(--accent);
        color: #fff; cursor: pointer; }
  .go:hover { background: var(--accent-hover); } .go:disabled { opacity: .6; cursor: default; }
"""
_CLOSE = ('<header><button type="button" aria-label="Close" onclick="window.pywebview.api.close()">'
          '&#xE8BB;</button></header>')


def page(title: str, body: str, *, progress: bool = False, button: str = "") -> str:
    """One message. With `progress`, a bar that setProgress(0..1) fills; with `button`, a
    button that lets the app go on."""
    extra = ""
    if progress:
        extra += ('<div class="track" role="progressbar" aria-label="Progress" aria-valuemin="0" aria-valuemax="100" '
                  'aria-valuenow="0"><div id="bar"></div></div><script>function setProgress(x) { const n = '
                  "Math.round(x * 100); document.getElementById('bar').style.width = n + '%'; "
                  "document.querySelector('.track').setAttribute('aria-valuenow', n); }</script>")
    if button:
        extra += (f'<button class="go" type="button" onclick="this.disabled = true; window.pywebview.api.go_on()">'
                  f'{escape(button)}</button>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Satyank</title><style>{_STYLE}'
            "main { text-align: center; } .go { margin-top: 20px; } .track { height: 6px; border-radius: 3px; "
            "background: var(--line); margin: 20px auto 0; max-width: 320px; overflow: hidden; } "
            "#bar { height: 100%; width: 0; background: var(--accent); }"
            f"</style></head><body>{_CLOSE}<main><h1>{escape(title)}</h1><p>{escape(body)}</p>{extra}</main></body></html>")


_CHOICE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Satyank</title><style>__STYLE__
  section[hidden] { display: none; }
  .lead { margin-bottom: 20px; }
  .opt { display: block; width: 100%; text-align: left; border: 1px solid var(--line); background: var(--card);
         color: inherit; border-radius: 12px; padding: 16px 18px; margin: 0 0 12px; cursor: pointer; }
  .opt:hover { border-color: var(--link); }
  .opt strong { display: block; font-size: 16px; } .opt span { display: block; color: var(--soft); text-wrap: pretty; }
  label { display: block; font-weight: 600; margin: 0 0 6px; }
  input { display: block; width: 100%; height: 42px; padding: 0 12px; margin: 0 0 16px; border: 1px solid var(--line);
          border-radius: 9px; background: var(--card); color: inherit; }
  #code { text-transform: uppercase; letter-spacing: .08em; }
  #code::placeholder { letter-spacing: .08em; }
  .row { display: flex; gap: 12px; align-items: center; }
  .back { min-height: 40px; border: 0; background: none; color: var(--link); font-weight: 600; padding: 0 8px;
          border-radius: 9px; cursor: pointer; }
  .err { color: var(--danger); background: var(--danger-bg); border-radius: 9px; padding: 10px 14px; margin: 0 0 16px; }
  .err:empty { display: none; }
  .places { list-style: none; margin: 0 0 16px; padding: 0; max-height: calc(100vh - 290px); overflow: auto; }
  .places li { display: flex; align-items: stretch; gap: 8px; margin: 0 0 10px; padding: 2px; }
  .places .opt { margin: 0; padding: 12px 16px; flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .places .opt:disabled { opacity: .6; cursor: default; }
  .forget { flex: none; border: 1px solid transparent; border-radius: 9px; background: none; color: var(--soft);
            padding: 0 10px; cursor: pointer; }
  .forget:hover { color: var(--danger); border-color: var(--line); }
</style></head><body>__CLOSE__
<main>
  <section id="places" hidden>
    <h1>Where do you want to go?</h1>
    <p class="lead">You used these before. You sign in again when you switch.</p>
    <p class="err" role="alert"></p>
    <ul class="places"></ul>
    <button class="go" type="button" data-to="edition">Add another</button>
  </section>
  <section id="edition" hidden>
    <h1>Which Satyank do you use?</h1>
    <p class="lead">You can change this later from Your account.</p>
    <button class="opt" type="button" data-to="person"><strong>Individual</strong>
      <span>A teacher runs Satyank on their own computer, and students join that computer.</span></button>
    <button class="opt" type="button" data-to="school"><strong>School</strong>
      <span>The school runs Satyank on its own computer, and everyone signs in to it.</span></button>
    <button class="back" type="button" data-to="places" id="to-places" hidden>Back</button>
  </section>
  <section id="person" hidden>
    <h1>Are you a teacher or a student?</h1>
    <p class="lead">In Individual, the teacher’s computer holds the whole class.</p>
    <button class="opt" type="button" id="teacher"><strong>I’m a teacher</strong>
      <span>Satyank runs on this computer and keeps your materials, grading and classes here.</span></button>
    <button class="opt" type="button" data-to="join"><strong>I’m a student</strong>
      <span>Join the classroom your teacher is hosting.</span></button>
    <button class="back" type="button" data-to="edition">Back</button>
  </section>
  <section id="join" hidden>
    <h1>Join your classroom</h1>
    <p class="lead">Your teacher’s screen shows the address and the code. Use the same network as your teacher.</p>
    <p class="err" role="alert"></p>
    <form>
      <label for="address">Address</label>
      <input id="address" type="text" placeholder="192.168.1.20" autocomplete="off" spellcheck="false" maxlength="120" required>
      <label for="code">Classroom code</label>
      <input id="code" type="text" placeholder="ABCD-EFGH" autocomplete="off" spellcheck="false" maxlength="20" required>
      <div class="row"><button class="go" type="submit" data-busy="Joining…">Join</button>
        <button class="back" type="button" data-to="person">Back</button></div>
    </form>
  </section>
  <section id="school" hidden>
    <h1>Sign in to your school</h1>
    <p class="lead">Type the address your school gave you. The school’s IT team sets up Satyank on the school’s computer first.</p>
    <p class="err" role="alert"></p>
    <form>
      <label for="url">School’s Satyank address</label>
      <input id="url" type="text" placeholder="satyank.example.edu" autocomplete="url" spellcheck="false" maxlength="300" required>
      <div class="row"><button class="go" type="submit" data-busy="Connecting…">Connect</button>
        <button class="back" type="button" data-to="edition">Back</button></div>
    </form>
  </section>
</main>
<script>
const start = __START__;
const el = (id) => document.getElementById(id);
function show(view, error = '') {
  for (const s of document.querySelectorAll('main > section')) s.hidden = s.id !== view;
  const err = el(view).querySelector('.err');
  if (err) err.textContent = error;
  const first = [...el(view).querySelectorAll('input')].find((i) => !i.value) || el(view).querySelector('input, .opt');
  if (first) first.focus({ focusVisible: first.tagName === 'INPUT' });
}
const KINDS = { classroom: 'Classroom at ', server: 'School at ', local: 'You are the teacher' };
function listPlaces(places) {
  const list = el('places').querySelector('ul');
  list.replaceChildren(...places.map((p) => {
    const row = document.createElement('li');
    const open = Object.assign(document.createElement('button'), { type: 'button', className: 'opt' });
    const name = document.createElement('strong'), where = document.createElement('span');
    name.textContent = p.name;
    where.textContent = KINDS[p.mode] + (p.address || (p.server_url || '').replace(/^https?:\/\//, ''));
    open.append(name, where);
    open.addEventListener('click', async () => {
      for (const b of list.querySelectorAll('button')) b.disabled = true;
      where.textContent = 'Opening…';
      const r = await window.pywebview.api.open_place(p.key).catch(() => ({ error: 'Something went wrong. Try again.' }));
      if (!r || !r.error) return;
      listPlaces(places);
      // The same form as the first time, filled in: the address may have changed
      if (p.mode === 'classroom') { el('address').value = p.address; el('code').value = p.code; show('join', r.error); }
      else if (p.mode === 'server') { el('url').value = p.server_url; show('school', r.error); }
      else show('places', r.error);
    });
    const forget = Object.assign(document.createElement('button'), { type: 'button', className: 'forget', textContent: 'Remove' });
    forget.setAttribute('aria-label', 'Remove ' + p.name + ' from this list');
    forget.addEventListener('click', async () => {
      const r = await window.pywebview.api.forget_place(p.key).catch(() => ({ error: 'Something went wrong. Try again.' }));
      if (r && r.error) return show('places', r.error);
      const left = places.filter((x) => x !== p);
      listPlaces(left);
      if (!left.length) show('edition');
    });
    // The teacher's own computer is never lost from view: removing it here would look like deleting it
    row.append(open, ...(p.mode === 'local' ? [] : [forget]));
    return row;
  }));
  el('to-places').hidden = !places.length;
}
listPlaces(start.places);
for (const b of document.querySelectorAll('[data-to]')) b.addEventListener('click', () => show(b.dataset.to));
el('teacher').addEventListener('click', () => window.pywebview.api.choose_local());
function onSubmit(view, call) {
  const go = el(view).querySelector('.go');
  const label = go.textContent;
  el(view).querySelector('form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (go.disabled) return;
    go.disabled = true; go.textContent = go.dataset.busy;
    el(view).querySelector('.err').textContent = '';
    const r = await call(window.pywebview.api).catch(() => ({ error: 'Something went wrong. Try again.' }));
    if (r && r.error) { el(view).querySelector('.err').textContent = r.error; go.disabled = false; go.textContent = label; }
  });
}
onSubmit('join', (api) => api.join(el('address').value, el('code').value));
onSubmit('school', (api) => api.connect(el('url').value));
el('address').value = start.address; el('code').value = start.code; el('url').value = start.url;
show(start.view, start.error);
</script></body></html>"""


def choice(view: str = "edition", *, error: str = "", url: str = "", address: str = "", code: str = "",
           places: Sequence[dict] = ()) -> str:
    """The first-start pages, opened at `view`: places (used before), edition, person, join or school."""
    start = json.dumps({"view": view, "error": error, "url": url, "address": address, "code": code,
                        "places": list(places)})
    start = start.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return _CHOICE.replace("__STYLE__", _STYLE).replace("__CLOSE__", _CLOSE).replace("__START__", start)
