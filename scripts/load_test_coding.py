"""Load test: many students running and submitting code against one Satyank server at once.

    python scripts/load_test_coding.py --server https://satyank.example.edu --admin principal --students 300
    python scripts/load_test_coding.py --server http://127.0.0.1:8000 --admin teacher --students 50 --insecure

The admin's password is read from SATYANK_ADMIN_PASSWORD or asked for. The script makes a
class "Load test <time>" with N students, an A + B problem (validated by the server's own
judge), and an assignment. Then every student at once signs in, opens the problem, presses
Run (on the sample) and then Submit (every test), and waits for each verdict. Last it
archives the class.

It reports failed requests by kind, how long Runs and Submits took from pressing the
button to the verdict (median, 95th percentile, slowest), and the verdicts. Every verdict
must be AC: anything else under load (a TLE, a judge error) means the server is too busy to
judge fairly. Exit code 0 means no errors and every verdict AC.

Judging these all runs on the server. The machine running the script only waits, but
keep it near the server: its network adds to every latency.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import secrets
import statistics
import sys
import time
from collections import Counter
from datetime import datetime

import httpx

H = {"X-Satyank-Request": "1"}
SOURCE = "a, b = map(int, input().split())\nprint(a + b)\n"


class Stats:
    def __init__(self):
        self.errors = Counter()
        self.latency = {"run": [], "submit": []}
        self.verdicts = {"run": Counter(), "submit": Counter()}

    def error(self, what: str, detail) -> None:
        self.errors[f"{what}: {detail}"] += 1


async def _ok(r: httpx.Response, what: str):
    if r.status_code >= 400:
        raise RuntimeError(f"{what}: HTTP {r.status_code} {r.text[:200]}")
    return r.json() if r.content else None


async def setup(client: httpx.AsyncClient, admin: str, password: str, n: int, prefix: str):
    await _ok(await client.post("/api/auth/login", json={"username": admin, "password": password}), "admin sign-in")
    cls = await _ok(await client.post("/api/classes", json={"name": f"Load test {prefix}"}), "class")
    sem = asyncio.Semaphore(20)
    students = []

    async def add(i):
        async with sem:
            username = f"lt-{prefix}-{i:03d}"
            r = await _ok(await client.post(f"/api/classes/{cls['id']}/students",
                                            json={"name": f"Load {i}", "roll_no": str(i), "username": username}),
                          "add student")
            students.append((username, r["row"]["code"]))

    await asyncio.gather(*(add(i) for i in range(n)))
    p = await _ok(await client.post("/api/coding/problems", json={"title": f"A plus B ({prefix})",
                                                                   "statement": "Print $a + b$."}), "problem")
    for body in ({"input": "1 2", "answer": "3", "group": "samples"}, {"input": "-5 5", "answer": "0"},
                 {"input": "1000000000 1000000000", "answer": "2000000000"}):
        await _ok(await client.post(f"/api/coding/problems/{p['id']}/tests", json=body), "test")
    await _ok(await client.post(f"/api/coding/problems/{p['id']}/solutions",
                                json={"name": "main", "language": "python", "source": SOURCE, "expected": "AC",
                                      "is_main": True}), "solution")
    await _ok(await client.post(f"/api/coding/problems/{p['id']}/validate"), "validate")
    for _ in range(180):
        jobs = await _ok(await client.get(f"/api/coding/problems/{p['id']}/jobs"), "validation")
        if jobs.get("ready"):
            break
        await asyncio.sleep(1)
    else:
        raise RuntimeError("The problem didn't validate in 3 minutes: is the judge on (manage sandbox-selftest)?")
    ca = await _ok(await client.post("/api/coding/assessments", json={
        "title": f"Load test {prefix}", "problems": [{"problem_id": p["id"], "points": 10}]}), "assessment")
    a = await _ok(await client.post("/api/assignments", json={
        "class_id": cls["id"], "kind": "coding", "title": f"Load test {prefix}", "code_assessment_id": ca["id"]}),
        "assignment")
    await _ok(await client.patch(f"/api/assignments/{a['id']}", json={
        "feedback_policy": "verdicts", "release_policy": "immediate", "languages": ["python"]}), "settings")
    await _ok(await client.post(f"/api/assignments/{a['id']}/status", json={"status": "published"}), "publish")
    return cls["id"], a["id"], p["id"], students


async def _wait_verdict(c: httpx.AsyncClient, jid: str, deadline: float):
    while time.monotonic() < deadline:
        j = (await c.get(f"/api/student/judgments/{jid}")).json()
        if j.get("status") == "done":
            return j.get("verdict") or "hidden"
        if j.get("status") == "failed":
            return "IE"
        await asyncio.sleep(0.75)          # what the page polls at
    return "timeout"


async def student(base, verify, username, code, aid, pid, stats: Stats, start: asyncio.Event, timeout: float):
    async with httpx.AsyncClient(base_url=base, headers=H, verify=verify, timeout=60) as c:
        password = f"load test {secrets.token_hex(6)}"
        try:
            await _ok(await c.post("/api/auth/redeem", json={"username": username, "code": code,
                                                             "new_password": password}), "redeem")
            await _ok(await c.get(f"/api/student/assignments/{aid}"), "open assignment")
            await _ok(await c.get(f"/api/student/assignments/{aid}/problems/{pid}"), "open problem")
        except (RuntimeError, httpx.HTTPError) as e:
            stats.error("sign-in", str(e).split(":")[0] if isinstance(e, RuntimeError) else type(e).__name__)
            return
        await start.wait()
        for kind in ("run", "submit"):
            t0 = time.monotonic()
            try:
                r = await c.post(f"/api/student/assignments/{aid}/problems/{pid}/{kind}",
                                 json={"language": "python", "source": SOURCE})
                body = await _ok(r, kind)
                verdict = await _wait_verdict(c, body["judgment_id"], t0 + timeout)
            except RuntimeError as e:
                stats.error(kind, str(e)[:80])
                continue
            except httpx.HTTPError as e:
                stats.error(kind, type(e).__name__)
                continue
            stats.latency[kind].append(time.monotonic() - t0)
            stats.verdicts[kind][verdict] += 1


def _summary(values):
    if not values:
        return "none"
    values = sorted(values)
    p95 = values[min(len(values) - 1, int(round(0.95 * (len(values) - 1))))]
    return f"median {statistics.median(values):.1f} s, 95th percentile {p95:.1f} s, slowest {values[-1]:.1f} s"


async def main_async(args) -> int:
    password = os.environ.get("SATYANK_ADMIN_PASSWORD") or getpass.getpass(f"Password for {args.admin}: ")
    verify = not args.insecure
    prefix = datetime.now().strftime("%m%d%H%M%S")
    async with httpx.AsyncClient(base_url=args.server, headers=H, verify=verify, timeout=60) as admin:
        print(f"Setting up {args.students} students on {args.server}…")
        class_id, aid, pid, students = await setup(admin, args.admin, password, args.students, prefix)
        stats = Stats()
        start = asyncio.Event()
        tasks = [asyncio.create_task(student(args.server, verify, u, code, aid, pid, stats, start, args.timeout))
                 for u, code in students]
        await asyncio.sleep(min(60, 2 + args.students / 20))    # let everyone sign in first
        print("Every student presses Run, then Submit…")
        t0 = time.monotonic()
        start.set()
        await asyncio.gather(*tasks)
        took = time.monotonic() - t0
        if not args.keep:
            await admin.post(f"/api/assignments/{aid}/status", json={"status": "archived"})
            await admin.patch(f"/api/classes/{class_id}", json={"archived": True})

    print(f"\n{args.students} students, {took:.0f} s from the first Run to the last verdict")
    for kind in ("run", "submit"):
        print(f"  {kind.title():<7} {len(stats.latency[kind])} judged: {_summary(stats.latency[kind])}")
        print(f"          verdicts: {dict(stats.verdicts[kind])}")
    if stats.errors:
        print("  Errors:")
        for what, n in stats.errors.most_common():
            print(f"    {n:>4} × {what}")
    bad = sum(n for k in stats.verdicts for v, n in stats.verdicts[k].items() if v != "AC")
    ok = not stats.errors and bad == 0 and all(len(stats.latency[k]) == args.students for k in stats.latency)
    p95 = sorted(stats.latency["run"])[int(0.95 * (len(stats.latency["run"]) - 1))] if stats.latency["run"] else None
    if p95 is not None and p95 > args.p95:
        print(f"  The 95th percentile of Run ({p95:.1f} s) is over {args.p95} s.")
        ok = False
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--server", required=True, help="e.g. https://satyank.example.edu")
    parser.add_argument("--admin", required=True, help="An admin or teacher account on that server")
    parser.add_argument("--students", type=int, default=300)
    parser.add_argument("--timeout", type=float, default=300, help="Seconds to wait for one verdict")
    parser.add_argument("--p95", type=float, default=5.0, help="Most a Run's 95th percentile may take (s)")
    parser.add_argument("--insecure", action="store_true", help="Don't check the TLS certificate (tests only)")
    parser.add_argument("--keep", action="store_true", help="Leave the class and assignment as they are")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
