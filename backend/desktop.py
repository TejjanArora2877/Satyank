"""Satyank as a desktop app: runs the backend in this process and shows it in a native window.

    npm --prefix frontend run build   # once, and after every frontend change
    python -m backend.desktop

The window uses the system web view (Edge WebView2 on Windows) and loads the built
frontend from the backend itself, so the page and /api share one address and no Vite
server is needed. Closing the window stops the backend. On Windows the page draws the
title bar itself (see desktop_titlebar.py).
"""
import json
import logging
import multiprocessing
import socket
import sys
import threading
import time
from html import escape
from pathlib import Path

import uvicorn
import webview

from backend import desktop_taskbar, desktop_titlebar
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


def main() -> None:
    multiprocessing.freeze_support()  # PDF extraction uses worker processes
    desktop_taskbar.claim_process()

    # Must be set before backend.app.main is imported: it decides what / serves.
    settings.SERVE_FRONTEND = True
    from backend.app.main import app

    problem = _startup_problem()
    first_page = _page(*problem) if problem else _page("Starting Satyank", "Loading your materials and assessments…")
    api = WindowApi()
    window = webview.create_window(
        "Satyank",
        html=first_page,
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

    server = uvicorn.Server(
        uvicorn.Config(app, host=settings.HOST, port=settings.PORT, log_level=settings.LOG_LEVEL.lower())
    )
    thread = threading.Thread(target=server.run, name="backend", daemon=True)

    def open_when_ready() -> None:
        if not problem:
            thread.start()
        window.events.loaded.wait()
        _use_own_title_bar(window, api)
        window.load_html(first_page)  # the title bar setting applies from the next page on
        if problem:
            return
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

    webview.start(open_when_ready, icon=ICON)  # returns when the window closes

    if problem:
        sys.exit(1)
    server.should_exit = True
    thread.join(timeout=10)


if __name__ == "__main__":
    main()
