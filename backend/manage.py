"""
Satyank administration commands.

    python -m backend.manage runtimes list
    python -m backend.manage runtimes install [NAME ...] [--from DIR] [--force]
    python -m backend.manage runtimes remove NAME ...
    python -m backend.manage sandbox-selftest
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


def cmd_runtimes(args) -> int:
    from backend.app.services.coding import toolchains

    if args.action == "list":
        print(f"Platform: {toolchains.platform_key()}")
        for row in toolchains.status():
            state = "installed" if row["installed"] else ("not installed" if row["available"] else "not available here")
            print(f"  {row['name']:<11} {row['version'] or '-':<14} {state:<19} {row['path'] or ''}")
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
    for check in result.checks:
        print(f"  {'pass' if check.passed else 'FAIL'}  {check.name:<38} {check.detail}")
    if result.error:
        print(f"  {result.error}")
    print(("Passed" if result.passed else "FAILED: judging stays off") + f" ({result.seconds} s)")
    return 0 if result.passed else 1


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

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
