"""Satyank as a desktop app: runs the backend in this process and shows it in a native window.

    npm --prefix frontend run build   # once, and after every frontend change
    python -m backend.desktop

The window uses the system web view (Edge WebView2 on Windows) and loads the built
frontend from the backend itself, so the page and /api share one address and no Vite
server is needed. Closing the window stops the backend. On Windows the page draws the
title bar itself (see desktop_titlebar.py).

On first start the app asks where Satyank runs (kept in desktop.json, see desktop_client.py):
on this computer (Individual mode: the backend runs here) or on the organization's server
(Enterprise mode: the window shows the server's pages and nothing runs or is stored here).
`python -m backend.desktop --choose` asks again.
"""
import json
import logging
import webbrowser
import multiprocessing
import socket
import sys
import threading
import time
from html import escape
from pathlib import Path

import uvicorn
import webview

from backend import desktop_client, desktop_taskbar, desktop_titlebar
from backend.app.config import settings

# The smallest page the interface is laid out for. Keep in step with --app-min-w /
# --app-min-h in frontend/src/index.css.
MIN_PAGE = (960, 600)
# pywebview's sizes are the outer window, page plus frame. With the page drawing the title
# bar, the frame is only the side and bottom borders; allow a little over what Windows 11
# uses so the page never drops under MIN_PAGE at other display scales.
FRAME = (24, 16)
MIN_SIZE = (MIN_PAGE[0] + FRAME[0], MIN_PAGE[1] + FRAME[1])
START_SIZE = (1280, 800)
STARTUP_TIMEOUT_S = 180
# Drawn by scripts/make_icon.py from the brand mark
ICON = str(Path(__file__).resolve().parent / "assets" / "satyank.ico")

logger = logging.getLogger("satyank.desktop")

# Shown before the interface loads. Its top strip is the title bar: it drags the window and
# has a close button, as the interface's own top bar does.
_PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
  html, body {{ height: 100%; margin: 0; }}
  body {{ display: grid; grid-template-rows: 48px 1fr; background: #f5f6f8; color: #111827;
         font: 15px/1.55 'Segoe UI', system-ui, sans-serif; }}
  header {{ display: flex; justify-content: flex-end; app-region: drag; }}
  header button {{ width: 46px; border: 0; background: none; color: inherit; cursor: default;
         font: 10px 'Segoe Fluent Icons', 'Segoe MDL2 Assets'; app-region: close; }}
  header button:hover {{ background: #c42b1c; color: #fff; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #151923; color: #e9ebf1; }}
    p {{ color: #bcc1cc; }}
  }}
  main {{ align-self: center; justify-self: center; max-width: 46ch; padding: 0 24px 48px; text-align: center; }}
  h1 {{ font-size: 18px; margin: 0 0 6px; }}
  p {{ margin: 0; color: #4b5563; }}
</style></head><body>
<header><button type="button" aria-label="Close" onclick="window.pywebview.api.close()">&#xE8BB;</button></header>
<main><h1>{title}</h1><p>{body}</p></main></body></html>"""


def _page(title: str, body: str) -> str:
    return _PAGE.format(title=escape(title), body=escape(body))


# Where Satyank runs. Shown in the app's own window only (never from a server's page).
_CHOICE = """<!doctype html><html><head><meta charset="utf-8"><style>
  html, body {{ height: 100%; margin: 0; }}
  body {{ display: grid; grid-template-rows: 48px 1fr; background: #f5f6f8; color: #111827;
         font: 15px/1.55 'Segoe UI', system-ui, sans-serif; }}
  header {{ display: flex; justify-content: flex-end; app-region: drag; }}
  header button {{ width: 46px; border: 0; background: none; color: inherit; cursor: default;
         font: 10px 'Segoe Fluent Icons', 'Segoe MDL2 Assets'; app-region: close; }}
  header button:hover {{ background: #c42b1c; color: #fff; }}
  main {{ align-self: center; justify-self: center; width: min(560px, 100% - 48px); padding-bottom: 48px; }}
  h1 {{ font-size: 20px; margin: 0 0 4px; }} p {{ margin: 0 0 16px; color: #4b5563; }}
  .opt {{ display: block; width: 100%; text-align: left; border: 1px solid #d5d9e0; background: #fff; color: inherit;
         border-radius: 12px; padding: 14px 16px; margin: 0 0 10px; font: inherit; cursor: pointer; }}
  .opt:hover {{ border-color: #2B50D8; }} .opt strong {{ display: block; }} .opt span {{ color: #4b5563; font-size: 14px; }}
  form {{ display: flex; gap: 8px; margin-top: 6px; }}
  input {{ flex: 1; font: inherit; padding: 8px 10px; border: 1px solid #d5d9e0; border-radius: 8px; }}
  .go {{ font: inherit; font-weight: 600; border: 0; border-radius: 8px; padding: 8px 14px; background: #2B50D8; color: #fff; }}
  .err {{ color: #b91c1c; min-height: 1.5em; margin: 6px 0 0; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #151923; color: #e9ebf1; }} p, .opt span {{ color: #bcc1cc; }}
    .opt, input {{ background: #1d2230; border-color: #343b4d; color: inherit; }}
  }}
</style></head><body>
<header><button type="button" aria-label="Close" onclick="window.pywebview.api.close()">&#xE8BB;</button></header>
<main>
  <h1>Where does Satyank run?</h1>
  <p>{intro}</p>
  <button class="opt" type="button" onclick="window.pywebview.api.choose_local()">
    <strong>On this computer</strong><span>Individual mode: your materials, grading and classes stay on this computer.</span></button>
  <div class="opt" role="group" aria-labelledby="org">
    <strong id="org">On my organization's server</strong>
    <span>Enterprise mode: sign in to your school, college or company's Satyank. Nothing is stored here.</span>
    <form onsubmit="event.preventDefault(); connect();">
      <input id="url" type="text" placeholder="satyank.example.edu" value="{url}" aria-label="Server address" autocomplete="url">
      <button class="go" type="submit" id="go">Connect</button>
    </form>
    <p class="err" id="err" role="alert">{error}</p>
  </div>
</main>
<script>
async function connect() {{
  const go = document.getElementById('go'); const err = document.getElementById('err');
  go.disabled = true; go.textContent = 'Connecting…'; err.textContent = '';
  const r = await window.pywebview.api.connect(document.getElementById('url').value);
  if (r && r.error) {{ err.textContent = r.error; go.disabled = false; go.textContent = 'Connect'; }}
}}
</script></body></html>"""


def _choice_page(intro: str = "You can change this later.", url: str = "", error: str = "") -> str:
    return _CHOICE.format(intro=escape(intro), url=escape(url, quote=True), error=escape(error))


def _windows_uses_dark_theme() -> bool:
    """Whether Windows is set to dark apps, as the interface follows it until the user picks."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def _port_taken(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _startup_problem() -> tuple[str, str] | None:
    """What stops the app from starting, as (title, explanation), or None."""
    from backend.app.main import FRONTEND_DIST

    if not (FRONTEND_DIST / "index.html").is_file():
        return (
            "The interface hasn't been built",
            "Run npm run build in the frontend folder, then open Satyank again.",
        )
    # A second backend on the same data folder would corrupt it, so never start one.
    if _port_taken(settings.HOST, settings.PORT):
        return (
            "Satyank is already running",
            f"Another program is using port {settings.PORT}, most likely another copy of "
            "Satyank or its development server. Close it, then open Satyank again.",
        )
    return None


def _start_url() -> str:
    """The first page. In Individual mode the window signs the installation's owner in with
    a single-use link (it works only from this computer), so no password is needed here."""
    base = f"http://{settings.HOST}:{settings.PORT}"
    if settings.SATYANK_MODE != "individual":
        return base + "/"
    from backend.app.services.auth import accounts

    token = accounts.issue_signin_link(accounts.ensure_owner())
    return f"{base}/auth/link?token={token}"


class WindowApi:
    """What the page's title bar calls, as window.pywebview.api.<method>()."""

    def __init__(self) -> None:
        self._window = None
        self._hwnd = None  # set once Satyank draws the title bar
        # Choosing where Satyank runs works only from the app's own choice page, never from
        # a page a server sent
        self._choosing = threading.Event()
        self._choice = None
        self._local_page = False
        self._server_url = None
        self._sign_in = None

    def window_state(self) -> dict:
        return {"custom_title_bar": self._hwnd is not None, "maximized": self.is_maximized()}

    def is_maximized(self) -> bool:
        return self._hwnd is not None and desktop_titlebar.is_maximized(self._hwnd)

    def minimize(self) -> None:
        self._window.minimize()

    def toggle_maximize(self) -> None:
        if self.is_maximized():
            self._window.restore()
        else:
            self._window.maximize()

    def close(self) -> None:
        self._window.destroy()

    # ── Where Satyank runs ───────────────────────────────────────────────────

    def _show_choice(self, **page) -> dict:
        self._choice = None
        self._choosing.clear()
        self._local_page = True
        self._window.load_html(_choice_page(**page))
        self._choosing.wait()
        self._local_page = False
        return self._choice

    def choose_local(self) -> None:
        if not self._local_page:
            return
        self._choice = {"mode": "local"}
        desktop_client.save(self._choice)
        self._choosing.set()

    def connect(self, address: str) -> dict:
        if not self._local_page:
            return {"error": "Not available here."}
        try:
            url = desktop_client.normalize_server_url(address)
            desktop_client.check_server(url)
        except ValueError as e:
            return {"error": str(e)}
        self._choice = {"mode": "server", "server_url": url}
        desktop_client.save(self._choice)
        self._choosing.set()
        return {"ok": True}

    def change_server(self) -> dict:
        """From the account page: forget the choice. A server's window asks again now; on
        this computer the backend is running, so the question comes at the next start."""
        desktop_client.reset()
        if self._server_url is None:
            return {"restart": True}
        threading.Thread(target=self._reconnect, daemon=True).start()
        return {"ok": True}

    def _reconnect(self) -> None:
        choice = self._show_choice(intro="Connect to another server, or use Satyank on this computer "
                                         "(that takes effect the next time Satyank opens).")
        if choice["mode"] == "server":
            self._open_server(choice["server_url"])
        else:
            self._window.load_html(_page("Close and open Satyank again",
                                         "Satyank will start on this computer next time."))

    def _open_server(self, url: str) -> None:
        self._server_url = url
        self._window.load_url(url + "/")

    def sign_in_with_browser(self, provider: str) -> bool:
        """Organization sign-in in the system browser (Google and Microsoft refuse web views)."""
        if self._server_url is None or provider not in desktop_client.PROVIDERS:
            return False
        if self._sign_in is not None:
            self._sign_in.stop()
        flow = desktop_client.BrowserSignIn(self._server_url, lambda code: self._window.load_url(flow.claim_url(code)))
        self._sign_in = flow
        webbrowser.open(flow.start(provider))
        return True


def _use_own_title_bar(window, api: WindowApi) -> None:
    """Swaps the system title bar for the page's own, and tells the page when the window
    is maximized or restored so it can switch the maximize button's glyph."""
    if not desktop_titlebar.supported():
        return
    from System import Action

    form = window.native
    form.Invoke(Action(lambda: setattr(api, "_hwnd", desktop_titlebar.install(form))))

    def report_state() -> None:
        state = json.dumps({"maximized": api.is_maximized()})
        window.run_js(f"window.dispatchEvent(new CustomEvent('satyank-window', {{ detail: {state} }}))")

    for event in (window.events.maximized, window.events.restored):
        event += report_state


def _connect_to_server(window, api: WindowApi, url: str) -> bool:
    """Opens the server's pages; False when the person chose this computer instead."""
    while True:
        try:
            desktop_client.check_server(url)
        except ValueError as e:
            choice = api._show_choice(intro="Satyank couldn't open your organization's server.", url=url, error=str(e))
            if choice["mode"] == "local":
                return False
            url = choice["server_url"]
            continue
        api._open_server(url)
        return True


def main() -> None:
    multiprocessing.freeze_support()  # PDF extraction uses worker processes
    desktop_taskbar.claim_process()
    if "--choose" in sys.argv[1:]:
        desktop_client.reset()
    choice = desktop_client.load()

    api = WindowApi()
    window = webview.create_window(
        "Satyank",
        html=_page("Starting Satyank", "Loading…"),
        js_api=api,
        width=START_SIZE[0],
        height=START_SIZE[1],
        min_size=MIN_SIZE,
        # Shown before the page paints: the light or dark ground (--ground in index.css)
        background_color="#151923" if _windows_uses_dark_theme() else "#F5F6F8",
    )
    api._window = window
    # Runs on the UI thread before the window first appears, as the taskbar needs
    window.events.before_show += lambda: desktop_taskbar.claim_window(window.native.Handle.ToInt64())
    local = {"server": None, "thread": None, "problem": None}

    def run_here() -> None:
        # Must be set before backend.app.main is imported: it decides what / serves.
        settings.SERVE_FRONTEND = True
        from backend.app.main import app

        problem = _startup_problem()
        local["problem"] = problem
        if problem:
            window.load_html(_page(*problem))
            return
        window.load_html(_page("Starting Satyank", "Loading your materials and assessments…"))
        server = uvicorn.Server(
            uvicorn.Config(app, host=settings.HOST, port=settings.PORT, log_level=settings.LOG_LEVEL.lower())
        )
        thread = threading.Thread(target=server.run, name="backend", daemon=True)
        local.update(server=server, thread=thread)
        thread.start()
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                logger.error("Backend did not start; see the log above.")
                window.load_html(_page(
                    "Satyank couldn't start",
                    "The grading engine stopped while starting. Run python -m backend.desktop "
                    "from a terminal to see why.",
                ))
                return
            time.sleep(0.1)
        window.load_url(_start_url())

    def open_when_ready() -> None:
        nonlocal choice
        window.events.loaded.wait()
        _use_own_title_bar(window, api)
        if choice is None:
            choice = api._show_choice(intro="Choose once; you can change it later from Your account.")
        else:
            window.load_html(_page("Starting Satyank", "Loading…"))  # the title bar applies from the next page on
        if choice["mode"] == "server" and _connect_to_server(window, api, choice["server_url"]):
            return
        run_here()

    webview.start(open_when_ready, icon=ICON)  # returns when the window closes

    if local["problem"]:
        sys.exit(1)
    if local["server"] is not None:
        local["server"].should_exit = True
        local["thread"].join(timeout=10)


if __name__ == "__main__":
    main()
