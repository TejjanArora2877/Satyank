"""
Satyank administration commands.

    python -m backend.manage runtimes list
    python -m backend.manage runtimes install [NAME ...] [--from DIR] [--force]
    python -m backend.manage runtimes remove NAME ...
    python -m backend.manage sandbox-selftest
    python -m backend.manage create-admin USERNAME [--name NAME]
    python -m backend.manage signin-link [USERNAME] [--dev]
    python -m backend.manage issue-code USERNAME
    python -m backend.manage users
    python -m backend.manage backup [--to DIR] [--keep N]
    python -m backend.manage move-data [--from DIR]
"""
from __future__ import annotations

import argparse
import logging
import sys


def _progress(label: str):
    def show(done: int, total):
        if total:
            pct = 100 * done / total
            sys.stdout.write(f"\r  {label}: {done / 1e6:7.1f} / {total / 1e6:.1f} MB ({pct:5.1f}%)")
        else:
            sys.stdout.write(f"\r  {label}: {done / 1e6:7.1f} MB")
        sys.stdout.flush()
    return show


def _percent(label: str):
    def show(done: float):
        sys.stdout.write(f"\r  {label}: {100 * done:5.1f}%")
        sys.stdout.flush()
    return show


def cmd_runtimes(args) -> int:
    from backend.app.services.coding import toolchains

    if args.action == "list":
        print(f"Platform: {toolchains.platform_key()}")
        for row in toolchains.status():
            if row["installed"]:
                state = "installed"
            elif row["available"]:
                state = "not installed"
            elif row["system"]:
                state = "from this computer"
            else:
                state = "not available here"
            print(f"  {row['name']:<11} {row['version'] or '-':<14} {state:<19} {row['path'] or row['note'] or ''}")
        return 0

    names = args.names or [r["name"] for r in toolchains.status() if r["available"]]
    failed = 0
    for name in names:
        try:
            if args.action == "install":
                print(f"Installing {name}...")
                home = toolchains.install(name, from_dir=args.from_dir, force=args.force,
                                          progress=_progress(name))
                print(f"\n  {name} is ready at {home}")
            else:
                print(f"{name}: {'removed' if toolchains.remove(name) else 'was not installed'}")
        except toolchains.RuntimeInstallError as exc:
            print(f"\n  {name}: {exc}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


def cmd_selftest(args) -> int:
    from backend.app.services.coding.sandbox import selftest

    result = selftest.run_selftest()
    print(f"Sandbox: {result.sandbox}")
    try:
        from backend.app.services.coding.sandbox import get_sandbox

        # Linux: bwrap+cgroup is accurate mode (a delegated cgroup), bwrap+rlimit basic mode
        print(f"Mode: {get_sandbox().mode()}")
    except Exception:  # noqa: BLE001 - the self-test result above already says what failed
        pass
    for check in result.checks:
        print(f"  {'pass' if check.passed else 'FAIL'}  {check.name:<38} {check.detail}")
    if result.error:
        print(f"  {result.error}")
    print(("Passed" if result.passed else "FAILED: judging stays off") + f" ({result.seconds} s)")
    return 0 if result.passed else 1


def _accounts():
    from backend.app.database import init_db
    from backend.app.services.auth import accounts

    init_db()
    return accounts


def cmd_create_admin(args) -> int:
    import getpass

    from backend.app.config import settings

    if settings.SATYANK_MODE == "individual":
        print("Individual mode has teachers and students only, so there is no admin to create. "
              "On a school's server, set SATYANK_MODE=enterprise first.")
        return 1
    accounts = _accounts()
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password for the new admin: ")
        if getpass.getpass("Type it again: ") != password:
            print("The two passwords differ; nothing was created.")
            return 1
    try:
        user = accounts.create_user(args.username, args.name or args.username, "admin", password=password)
    except ValueError as e:  # a taken username or a password the rules refuse
        print(e)
        return 1
    print(f"Created admin {user.username}. Sign in with this username and password.")
    return 0


def cmd_signin_link(args) -> int:
    from backend.app.config import settings

    accounts = _accounts()
    if args.username:
        user = accounts.find_user(args.username)
        if user is None or user.disabled:
            print(f"No active account is called {args.username}.")
            return 1
    elif settings.SATYANK_MODE == "individual":
        user = accounts.ensure_owner()
    else:
        admins, _ = accounts.list_users(role="admin", limit=1)
        if not admins:
            print("There are no accounts yet. Run: python -m backend.manage create-admin USERNAME")
            return 1
        user = admins[0]
    token = accounts.issue_signin_link(user)
    base = "http://127.0.0.1:5173" if args.dev else f"http://{settings.HOST}:{settings.PORT}"
    print(f"Signs in {user.username} once, on this computer, within {accounts.SIGNIN_LINK_SECONDS // 60} minutes:")
    print(f"{base}/api/auth/link?token={token}")
    return 0


def cmd_issue_code(args) -> int:
    accounts = _accounts()
    user = accounts.find_user(args.username)
    if user is None:
        print(f"No account is called {args.username}.")
        return 1
    code = accounts.issue_password_code(user)
    print(f"Code for {user.username} (works once, for {accounts.SET_PASSWORD_CODE_DAYS} days): {code}")
    print("They enter it under \"Have a code?\" on the sign-in page to set a password.")
    return 0


def cmd_users(args) -> int:
    accounts = _accounts()
    users, total = accounts.list_users(limit=10000)
    for u in users:
        flags = ", ".join(f for f, on in (("owner", u.is_owner), ("off", u.disabled),
                                          ("no password", not u.has_password)) if on)
        print(f"{u.role:<8} {u.username:<24} {u.display_name}{f'  ({flags})' if flags else ''}")
    print(f"{total} account{'s' if total != 1 else ''}")
    return 0


def cmd_move_data(args) -> int:
    from pathlib import Path

    from backend.app import data_folder

    source = Path(args.source).expanduser() if args.source else None
    if source is not None and not data_folder.has_data(source):
        source = source / "backend" / "data"     # the app's folder was given
    try:
        target = data_folder.move(source, progress=_percent("Copying"))
    except data_folder.MoveError as e:
        print(f"\nNothing was moved. {e}", file=sys.stderr)
        return 1
    print(f"\nSatyank's data is now in {target}. The old folder is unchanged; delete it once you have "
          "checked that everything is there.")
    return 0


def cmd_backup(args) -> int:
    from backend.app.services import backup

    path = backup.create(args.to, keep=args.keep)
    print(f"Backed up to {path}")
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="python -m backend.manage", description="Satyank administration")
    sub = parser.add_subparsers(dest="command", required=True)

    rt = sub.add_parser("runtimes", help="Language runtimes used by the code judge")
    rt.add_argument("action", choices=["list", "install", "remove"])
    rt.add_argument("names", nargs="*", help="Runtimes (default: all available on this platform)")
    rt.add_argument("--from", dest="from_dir", help="Install from archives already in this folder (offline)")
    rt.add_argument("--force", action="store_true", help="Reinstall even if already installed")
    rt.set_defaults(func=cmd_runtimes)

    st = sub.add_parser("sandbox-selftest", help="Check that the code sandbox blocks what it must")
    st.set_defaults(func=cmd_selftest)

    ca = sub.add_parser("create-admin", help="Create an admin account (the first one on a server)")
    ca.add_argument("username")
    ca.add_argument("--name", help="Name shown in Satyank (default: the username)")
    ca.add_argument("--password-stdin", action="store_true", help="Read the password from standard input")
    ca.set_defaults(func=cmd_create_admin)

    sl = sub.add_parser("signin-link", help="Print a one-time sign-in link that works on this computer")
    sl.add_argument("username", nargs="?", help="Account to sign in (default: the owner, or the first admin)")
    sl.add_argument("--dev", action="store_true", help="Link to the Vite dev server (npm run dev) instead")
    sl.set_defaults(func=cmd_signin_link)

    ic = sub.add_parser("issue-code", help="Print a one-time code that lets an account set a new password")
    ic.add_argument("username")
    ic.set_defaults(func=cmd_issue_code)

    mv = sub.add_parser("move-data", help="Copy an earlier version's data to the data folder in your home folder")
    mv.add_argument("--from", dest="source", help="The earlier Satyank's folder (default: this one)")
    mv.set_defaults(func=cmd_move_data)

    us = sub.add_parser("users", help="List accounts")
    us.set_defaults(func=cmd_users)

    bk = sub.add_parser("backup", help="Copy the database and stored files while Satyank runs")
    bk.add_argument("--to", help="Folder for the backups (default: DATA_DIR/backups)")
    bk.add_argument("--keep", type=int, default=14, help="How many backups to keep (default 14; 0 keeps all)")
    bk.set_defaults(func=cmd_backup)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
