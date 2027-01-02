"""Satyank as a desktop app: runs the backend in this process and shows it in a native window.

    npm --prefix frontend run build   # once, and after every frontend change
    python -m backend.desktop

The window uses the system web view (Edge WebView2 on Windows) and loads the built
frontend from the backend itself, so the page and /api share one address and no Vite
server is needed. Closing the window stops the backend. On Windows the page draws the
title bar itself (see desktop_titlebar.py).

On first start the app asks which Satyank this is (kept in desktop.json, see desktop_client.py):
    Individual, teacher   the backend runs here and keeps its data on this computer
    Individual, student   the window shows a teacher's classroom (desktop_classroom.py)
    School                the window shows the school's server (Enterprise mode)
Only a teacher's choice imports the backend: the others need just requirements-client.txt,
and nothing runs or is stored on those computers.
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
from pathlib import Path

import uvicorn
import webview

# Nothing from backend.app here: importing its settings creates the data folder
from backend import classroom_code, desktop_classroom, desktop_client, desktop_pages, desktop_taskbar, desktop_titlebar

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
    from backend.app.config import BASE_DIR, settings

    if not (BASE_DIR / "frontend" / "dist" / "index.html").is_file():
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
    from backend.app.config import settings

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
        self._going_on = threading.Event()
        self._open = None           # set by main(): opens what was chosen
        self._server_url = None     # the school's server, when the window shows one
        self._relay = None          # the connection to a teacher's classroom, when joined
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

    def _show_choice(self, view: str = "start", **page) -> dict:
        self._choice = None
        self._choosing.clear()
        self._local_page = True
        known = desktop_client.places()
        if view == "start":
            view = "places" if known else "edition"
        self._window.load_html(desktop_pages.choice(view, places=known, **page))
        self._choosing.wait()
        self._local_page = False
        return self._choice

    def _chosen(self, choice: dict, name: str = "") -> None:
        self._choice = choice
        desktop_client.save(choice, name=name)
        self._choosing.set()

    def _ask_to_go_on(self, title: str, body: str, button: str) -> None:
        self._going_on.clear()
        self._local_page = True
        self._window.load_html(desktop_pages.page(title, body, button=button))
        self._going_on.wait()
        self._local_page = False

    def go_on(self) -> None:
        if self._local_page:
            self._going_on.set()

    def choose_local(self) -> None:
        if self._local_page:
            self._chosen({"mode": "local"})

    def connect(self, address: str) -> dict:
        """School: the server's address."""
        if not self._local_page:
            return {"error": "Not available here."}
        try:
            url = desktop_client.normalize_server_url(address)
            desktop_client.check_server(url)
        except ValueError as e:
            return {"error": str(e)}
        self._chosen({"mode": "server", "server_url": url})
        return {"ok": True}

    def join(self, address: str, code: str) -> dict:
        """Individual, student: the address and code on the teacher's screen."""
        if not self._local_page:
            return {"error": "Not available here."}
        try:
            address = desktop_classroom.normalize_address(address)
            code = classroom_code.normalize(code)
            self._relay = desktop_classroom.Relay(address, code)
        except ValueError as e:
            return {"error": str(e)}
        self._chosen({"mode": "classroom", "address": address, "code": code}, self._relay.name)
        return {"ok": True}

    def open_place(self, key: str) -> dict:
        """One of the places used before, from the list."""
        place = next((p for p in desktop_client.places() if p["key"] == key), None)
        if not self._local_page or place is None:
            return {"error": "Not available here."}
        if place["mode"] == "classroom":
            return self.join(place["address"], place["code"])
        if place["mode"] == "server":
            return self.connect(place["server_url"])
        self.choose_local()
        return {"ok": True}

    def forget_place(self, key: str) -> dict:
        if not self._local_page:
            return {"error": "Not available here."}
        desktop_client.forget(key)
        return {"ok": True}

    def change_server(self) -> dict:
        """From the account or sign-in page: show the places used before, and ask. A window showing a classroom
        or a school asks again now; on a teacher's computer the backend is running, so the
        question comes at the next start."""
        desktop_client.reset()
        if self._server_url is None and self._relay is None:
            return {"restart": True}
        threading.Thread(target=self._choose_again, daemon=True).start()
        return {"ok": True}

    def _choose_again(self) -> None:
        # Cookies don't tell ports apart: the next classroom must not be sent this one's session
        self._window.clear_cookies()
        relay, self._relay, self._server_url = self._relay, None, None
        choice = self._show_choice()
        if relay is not None:
            relay.stop()
        self._open(choice)

    def _open_server(self, url: str) -> None:
        self._server_url = url
        self._window.load_url(url + "/")

    def _open_classroom(self, choice: dict) -> None:
        """Opens the classroom; ValueError says why it can't."""
        if self._relay is None:
            self._relay = desktop_classroom.Relay(choice["address"], choice["code"])
        try:
            self._window.load_url(self._relay.start() + "/")
        except ValueError:
            self._relay = None
            raise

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


def _move_data(window, api: WindowApi) -> None:
    """Once, after an update from a version that kept its data in the app's folder."""
    from backend.app import data_folder
    from backend.app.config import settings

    window.load_html(desktop_pages.page(
        "Moving your data", f"Satyank is copying your work to {data_folder.home_folder()}, so updating the app can't "
        "touch it. This happens once.", progress=True))
    shown = -1

    def progress(done: float) -> None:
        nonlocal shown
        if int(done * 100) != shown:
            shown = int(done * 100)
            window.run_js(f"window.setProgress && setProgress({done:.3f})")

    try:
        settings.use_data_folder(data_folder.move(progress=progress))
    except data_folder.MoveError as e:
        logger.warning("The data stays in %s: %s", settings.DATA_DIR, e)
        api._ask_to_go_on("Your data hasn't moved yet", f"{e} Nothing was changed: your work is safe where it was. "
                          "Satyank will try again next time it opens.", "Continue")


def main() -> None:
    multiprocessing.freeze_support()  # PDF extraction uses worker processes
    desktop_taskbar.claim_process()
    if "--choose" in sys.argv[1:]:
        desktop_client.reset()
    choice = desktop_client.load()

    api = WindowApi()
    window = webview.create_window(
        "Satyank",
        html=desktop_pages.page("Starting Satyank", "Loading…"),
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
        from backend.app.config import settings

        # Must be set before backend.app.main is imported: it decides what / serves.
        settings.SERVE_FRONTEND = True
        problem = _startup_problem()
        local["problem"] = problem
        if problem:
            window.load_html(desktop_pages.page(*problem))
            return
        # Before the rest of the backend is imported: it reads the storage paths
        if settings.data_awaits_move():
            _move_data(window, api)
        window.load_html(desktop_pages.page("Starting Satyank", "Loading your materials and assessments…"))
        from backend.app.main import app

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
                window.load_html(desktop_pages.page(
                    "Satyank couldn't start",
                    "The grading engine stopped while starting. Run python -m backend.desktop "
                    "from a terminal to see why.",
                ))
                return
            time.sleep(0.1)
        window.load_url(_start_url())

    def open_choice(choice: dict) -> None:
        while choice["mode"] != "local":
            try:
                if choice["mode"] == "classroom":
                    return api._open_classroom(choice)
                desktop_client.check_server(choice["server_url"])
                return api._open_server(choice["server_url"])
            except ValueError as e:
                # Not reachable now: the same form again, filled in, with Join or Connect to retry
                if choice["mode"] == "classroom":
                    choice = api._show_choice("join", error=str(e), address=choice["address"], code=choice["code"])
                else:
                    choice = api._show_choice("school", error=str(e), url=choice["server_url"])
        run_here()

    api._open = open_choice

    def open_when_ready() -> None:
        window.events.loaded.wait()
        _use_own_title_bar(window, api)
        if choice is not None:
            # The title bar applies from the next page on
            window.load_html(desktop_pages.page("Starting Satyank", "Loading…"))
        open_choice(choice or api._show_choice())

    webview.start(open_when_ready, icon=ICON)  # returns when the window closes

    if local["problem"]:
        sys.exit(1)
    if local["server"] is not None:
        local["server"].should_exit = True
        local["thread"].join(timeout=10)


if __name__ == "__main__":
    main()
