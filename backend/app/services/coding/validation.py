"""
Validating a problem before students see it, and generating its answers.

Validation (the gate for "ready") checks, for the problem's current version:
    - there are tests, and every test has an answer (a custom checker may do without);
    - every input passes the validator, if the problem has one (exit code 0 means valid);
    - there is a main (correct) solution, and every correct solution is accepted on every test;
    - every wrong solution gets the verdict it is written for, on at least one test
      (FAIL: any verdict but Accepted);
    - the main solution uses at most half of the time limit (a warning, not a failure).
Passing marks the problem ready. If the problem changes while it is being validated, the
report is kept but the problem is not marked ready.

Generating answers runs the main solution twice on every input; a test is answered only if
both runs finish normally with identical output (a program that prints something different
each time would make an unfair test).
"""
from __future__ import annotations

import json
import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.database import get_db
from backend.app.errors import UserFacingError

from . import judge as J, paths, queue, store, submissions
from .languages import registry

logger = logging.getLogger(__name__)

SLOW_SHARE = 0.5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def request(kind: str, problem_id: str, user) -> Dict[str, Any]:
    """Queues validation or answer generation for a problem (one at a time per problem)."""
    p = store.get_problem(problem_id, user)
    if kind == "generate":
        if p["kind"] == "web":
            raise UserFacingError("Web tests have no answers to generate: their checks are in the tests.")
        if not any(s["is_main"] for s in p["solutions"]):
            raise UserFacingError("Add a correct reference solution first: answers are generated from it.")
        if not store.judge_tests(problem_id):
            raise UserFacingError("Add test inputs first.")
    existing = queue.active_job(kind, problem_id)
    if existing:
        return existing
    with get_db() as conn:
        job_id = queue.enqueue(conn, kind, problem_id, queue.PRIORITY[kind], user.id if user else None)
    queue.service.start()
    queue.service.wake()
    return queue.latest_job(kind, problem_id) or {"id": job_id, "status": "queued"}


def _verdict_counts(result: J.Judgment) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for t in result.tests:
        counts[t.verdict] = counts.get(t.verdict, 0) + 1
    return counts


def _solution_meets(expected: str, result: J.Judgment) -> bool:
    if result.verdict == "IE":
        return False
    if expected == "AC":
        return result.verdict == "AC"
    if expected == "FAIL":
        return result.verdict != "AC"
    if expected == "CE":
        return result.verdict == "CE"
    return any(t.verdict == expected for t in result.tests)


def _run_validator(p: Dict[str, Any], tests: List[Dict[str, Any]], worker: int, core: Optional[int]) -> List[Dict[str, Any]]:
    v = p["validator"]
    cases = [J.TestCase(name=t["name"], input_path=store.input_path(p["id"], t["id"]), answer_path=None,
                        group="main") for t in tests]
    result = J.judge(v["source"].encode("utf-8"), v["language"], cases,
                     limits=J.ProblemLimits(time_limit_ms=10_000, memory_mb=1024), worker=worker, cpu_core=core)
    if result.verdict == "CE":
        return [{"test": None, "problem": "The validator did not compile:\n" + result.compile_output[:2000]}]
    problems = []
    for t in result.tests:
        if t.verdict == "OK":
            continue
        detail = (t.stderr or t.stdout or t.message).strip()[:500]
        problems.append({"test": t.name, "problem": ("Invalid input: " + detail) if t.verdict == "RE"
                         else f"The validator stopped: {t.message}"})
    return problems


def handle_validate_job(job: dict, worker: int, core: Optional[int]) -> None:
    pid = job["ref_id"]
    try:
        p = store.get_problem(pid)
    except store.NotFound:
        return
    version = p["version"]
    tests = store.judge_tests(pid)
    report: Dict[str, Any] = {"version": version, "started_at": _now(), "checks": [], "solutions": [], "warnings": []}

    def check(name: str, ok: bool, detail: str = "") -> None:
        report["checks"].append({"name": name, "ok": ok, "detail": detail})

    check("The problem has tests", bool(tests), f"{len(tests)} test(s)" if tests else "Add at least one test.")
    missing = [t["name"] for t in tests if not t["answer_sha256"]]
    if p["checker"]["kind"] != "custom" and p["kind"] != "web":
        check("Every test has an answer", not missing,
              "Missing: " + ", ".join(missing[:10]) + (" …" if len(missing) > 10 else "") if missing else "")
    if tests and all(t["is_sample"] for t in tests):
        report["warnings"].append("Every test is a sample: students will see all of them.")
    if p["validator"] and tests:
        problems = _run_validator(p, tests, worker, core)
        check("Every input passes the validator", not problems,
              "; ".join((f"{x['test']}: " if x["test"] else "") + x["problem"] for x in problems[:5]))
    main = next((s for s in p["solutions"] if s["is_main"]), None)
    check("There is a correct main solution", main is not None,
          "" if main else "Add a reference solution that is accepted on every test.")

    if tests:
        total = len(p["solutions"])
        for index, sol in enumerate(p["solutions"]):
            queue.set_progress(pid, index, total)
            lang_ok = registry.availability(registry.get(sol["language"])) is None
            if not lang_ok:
                report["solutions"].append({"id": sol["id"], "name": sol["name"], "language": sol["language"],
                                            "expected": sol["expected"], "ok": False, "verdict": None,
                                            "detail": "This language can't run on this computer."})
                continue
            result = submissions.judge_problem_tests(p, sol["source"].encode("utf-8"), sol["language"], tests,
                                                     worker, core)
            ok = _solution_meets(sol["expected"], result)
            # A browser test has no CPU time of its own: its whole time counts
            slowest = max((t.wall_ms if p["kind"] == "web" else t.cpu_ms for t in result.tests), default=0)
            entry = {"id": sol["id"], "name": sol["name"], "language": sol["language"], "expected": sol["expected"],
                     "ok": ok, "verdict": result.verdict, "score": result.score, "max_score": result.max_score,
                     "verdicts": _verdict_counts(result), "slowest_ms": slowest,
                     "limit_ms": result.limits.get("time_ms"), "detail": ""}
            if not ok:
                bad = next((t for t in result.tests if t.verdict not in ("AC",)), None) if sol["expected"] == "AC" else None
                entry["detail"] = (result.compile_output[:1500] if result.verdict == "CE" else
                                   f"Test {bad.name}: {J.VERDICT_TEXT.get(bad.verdict, bad.verdict)}. {bad.message}"[:600]
                                   if bad else f"Got {J.VERDICT_TEXT.get(result.verdict, result.verdict)} instead.")
            if sol["is_main"] and ok and result.limits.get("time_ms") and slowest > SLOW_SHARE * result.limits["time_ms"]:
                report["warnings"].append(
                    f"The main solution needs {slowest} ms of the {result.limits['time_ms']} ms limit on its slowest "
                    "test: students' correct solutions may be slower. Consider a larger time limit.")
            report["solutions"].append(entry)
    for s in report["solutions"]:
        check(f"{s['name']} ({s['language']}) gets {s['expected']}", s["ok"], s["detail"])

    report["passed"] = all(c["ok"] for c in report["checks"])
    report["finished_at"] = _now()
    with get_db() as conn:
        row = conn.execute("SELECT version FROM code_problems WHERE id = ?", (pid,)).fetchone()
        if row is None:
            return
        if row["version"] != version:
            report["passed"] = False
            report["warnings"].append("The problem changed while it was being validated: validate it again.")
        conn.execute("UPDATE code_problems SET validation = ? WHERE id = ?", (json.dumps(report), pid))
        if report["passed"]:
            conn.execute("UPDATE code_problems SET validated_version = ?, status = 'ready' WHERE id = ? AND version = ?",
                         (version, pid, version))


def handle_generate_job(job: dict, worker: int, core: Optional[int]) -> None:
    pid = job["ref_id"]
    try:
        p = store.get_problem(pid)
    except store.NotFound:
        return
    main = next((s for s in p["solutions"] if s["is_main"]), None)
    if main is None:
        raise UserFacingError("There is no main solution to generate answers from.")
    tests = store.judge_tests(pid)
    work = paths.runs_dir() / f"generate-{uuid.uuid4().hex[:12]}"
    outputs: List[Path] = [work / "first", work / "second"]
    try:
        for i, folder in enumerate(outputs):
            folder.mkdir(parents=True)
            queue.set_progress(pid, i, 2)
            result = submissions.judge_problem_tests(p, main["source"].encode("utf-8"), main["language"], tests,
                                                     worker, core, keep_outputs=folder, ignore_answers=True)
            if result.verdict == "CE":
                raise UserFacingError("The main solution did not compile:\n" + result.compile_output[:1500])
            failed = [t for t in result.tests if t.verdict != "OK"]
            if failed:
                t = failed[0]
                raise UserFacingError(f"The main solution failed on test {t.name}: "
                                      f"{J.VERDICT_TEXT.get(t.verdict, t.verdict)}. {t.message}"[:800])
        answers: Dict[str, bytes] = {}
        differ = []
        for index, t in enumerate(tests):
            a = (outputs[0] / J.output_name(index)).read_bytes()
            b = (outputs[1] / J.output_name(index)).read_bytes()
            if a != b:
                differ.append(t["name"])
            answers[t["id"]] = a
        if differ:
            raise UserFacingError("The main solution printed different output on two runs of test(s) "
                                  + ", ".join(differ[:10]) + ": the answers would not be reliable.")
        store.set_answers(pid, answers, p["version"])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def handle_failure(job: dict, error: str) -> None:
    if job["kind"] == "validate":
        report = {"passed": False, "finished_at": _now(), "checks": [
            {"name": "Validation ran", "ok": False, "detail": error[:1000]}], "solutions": [], "warnings": []}
        with get_db() as conn:
            conn.execute("UPDATE code_problems SET validation = ? WHERE id = ?", (json.dumps(report), job["ref_id"]))


def _generate_job(job, worker, core):
    try:
        handle_generate_job(job, worker, core)
    except UserFacingError as exc:
        # A problem with the teacher's data, not the judge: don't retry, report it
        with get_db() as conn:
            conn.execute("UPDATE code_jobs SET attempts = ? WHERE id = ?", (queue.MAX_ATTEMPTS, job["id"]))
        job["attempts"] = queue.MAX_ATTEMPTS
        raise RuntimeError(str(exc)) from exc


queue.register("validate", handle_validate_job, handle_failure)
queue.register("generate", _generate_job, handle_failure)


def job_state(kind: str, problem_id: str) -> Optional[Dict[str, Any]]:
    job = queue.latest_job(kind, problem_id)
    if job is None:
        return None
    out = {"id": job["id"], "status": job["status"], "error": job["error"] if job["status"] == "failed" else None,
           "created_at": job["created_at"], "finished_at": job["finished_at"]}
    done = queue.progress(problem_id)
    if done and job["status"] in ("queued", "running"):
        out["progress"] = {"done": done[0], "total": done[1]}
    return out
