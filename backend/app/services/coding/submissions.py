"""
Submissions and judgments: storing code, queueing it, judging it and keeping the results.

Kinds of submission:
    playground  any code with your own input, no problem (teachers' scratchpad)
    run         a problem's sample tests, or your own input
    submit      every test of a problem
    graded      a student's code a teacher uploaded or imported, in a code assessment
    solution    a reference or wrong solution, judged while validating the problem

Every judgment keeps what is needed to reproduce it: the problem's version and a hash of
its tests, limits, language and toolchain versions, sandbox, worker and computer. A rejudge
adds a new judgment; it becomes the current one when it finishes (unless the judge itself
failed, so a judge error never replaces a real result).
"""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError

from . import functions, judge as J, paths, queue, store
from .languages import registry
from .languages.registry import LanguageUnavailable, SourceProblem
from .sandbox import SandboxUnavailable

logger = logging.getLogger(__name__)

PLAYGROUND_EXCERPT = 64 * 1024
MAX_STDIN_BYTES = 1024 * 1024
INTERACTIVE = ("playground", "run", "submit")


class RateLimited(UserFacingError):
    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        self.retry_after = retry_after


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ─── Creating ────────────────────────────────────────────────────────────────

def _check_rate(conn, user, kind: str) -> None:
    if user is None or kind not in INTERACTIVE:
        return
    group = ("playground", "run") if kind != "submit" else ("submit",)
    marks = ",".join("?" * len(group))
    busy = conn.execute(f"""SELECT COUNT(*) FROM code_judgments j JOIN code_submissions s ON s.id = j.submission_id
                            WHERE s.user_id = ? AND s.kind IN ({marks}) AND j.status IN ('queued', 'running')""",
                        (user.id, *group)).fetchone()[0]
    if busy:
        what = "Submit" if kind == "submit" else "Run"
        raise RateLimited(f"Your last {what} is still being judged. Wait for it to finish.", 2)
    if kind != "submit":
        since = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        recent = conn.execute("SELECT COUNT(*) FROM code_submissions WHERE user_id = ? AND kind IN ('playground', 'run') "
                              "AND created_at > ?", (user.id, since)).fetchone()[0]
        if recent >= settings.CODE_RUNS_PER_MINUTE:
            raise RateLimited(f"You can run code {settings.CODE_RUNS_PER_MINUTE} times a minute. Try again shortly.", 20)


def check_language(lang_id: str, problem: Optional[Dict[str, Any]]) -> None:
    try:
        lang = registry.get(lang_id)
    except (KeyError, LanguageUnavailable) as exc:
        raise UserFacingError(f"Unknown language “{lang_id}”.") from exc
    if problem is not None and lang_id not in store.allowed_languages(problem):
        raise UserFacingError(f"This problem can't be solved in {lang.name}.")
    if problem is None and lang.family == "sql":
        raise UserFacingError("SQL runs only on SQL problems, against their tables.")
    if problem is None and lang.family == "web":
        raise UserFacingError("Web pages run in their preview; they are judged only on web problems.")
    reason = registry.availability(lang)
    if reason:
        raise UserFacingError(f"{lang.name} can't run on this server: {reason}")


def create(kind: str, user, language: str, source: bytes, problem: Optional[Dict[str, Any]] = None,
           stdin: Optional[str] = None, assessment_id: Optional[str] = None, batch_id: Optional[str] = None,
           student_key: Optional[str] = None, student_name: Optional[str] = None, filename: Optional[str] = None,
           owner_id: Optional[str] = None, assignment_id: Optional[str] = None, auto_submitted: bool = False,
           priority: Optional[int] = None, conn=None, precheck: Optional[Callable[[Any], None]] = None) -> Dict[str, str]:
    """Stores a submission with its first judgment and queues it: {submission_id, judgment_id}.
    priority: where it waits in the queue, when not the kind's usual place (see queue.PRIORITY).
    auto_submitted: made for the student when a timed test ended (no rate limit).
    precheck(conn) runs in the same write transaction as the insert, after the rate checks:
    limits checked there (such as an assignment's submission count) can't be raced past by
    two requests at once."""
    check_language(language, problem if kind != "solution" else None)
    try:
        text = J.decode_source(source)
    except SourceProblem as exc:
        raise UserFacingError(str(exc)) from exc
    if stdin is not None and len(stdin.encode("utf-8")) > MAX_STDIN_BYTES:
        raise UserFacingError("The input is larger than 1 MB.")
    if registry.get(language).family == "web":
        from . import web
        if stdin is not None:
            raise UserFacingError("A web page doesn't read input: try it in the preview.")
        try:
            text = web.bundle(web.parse_files(text, language))   # one file uploaded becomes a bundle
        except SourceProblem as exc:
            raise UserFacingError(str(exc)) from exc
    sid, jid = str(uuid.uuid4()), str(uuid.uuid4())
    ts = _now()

    def write(c):
        if not auto_submitted:
            _check_rate(c, user, kind)
        if precheck is not None:
            precheck(c)
        c.execute("""INSERT INTO code_submissions (id, owner_id, user_id, kind, problem_id, assessment_id, batch_id,
                         student_key, student_name, language, source, source_sha256, filename, stdin, created_at,
                         assignment_id, auto_submitted)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                  (sid, owner_id if owner_id is not None else (user.id if user else None), user.id if user else None,
                   kind, problem["id"] if problem else None, assessment_id, batch_id, student_key, student_name,
                   language, text, hashlib.sha256(text.encode("utf-8")).hexdigest(), filename, stdin, ts,
                   assignment_id, int(auto_submitted)))
        c.execute("INSERT INTO code_judgments (id, submission_id, is_current, reason, status, created_at) "
                  "VALUES (?, ?, 1, 'submit', 'queued', ?)", (jid, sid, ts))
        queue.enqueue(c, "judge", jid, queue.PRIORITY[kind] if priority is None else priority, owner_id)

    if conn is not None:
        write(conn)
    else:
        with get_db() as c:
            # Take the write lock before counting, so the checks and the insert are one step:
            # two requests at once can't both see "nothing running yet" and both go in
            c.execute("BEGIN IMMEDIATE")
            write(c)
        queue.service.start()
        queue.service.wake()
    return {"submission_id": sid, "judgment_id": jid}


def rejudge(submission_ids: List[str], user=None) -> int:
    """Queues a new judgment for each submission; it replaces the current one when it finishes."""
    count = 0
    with get_db() as conn:
        for sid in submission_ids:
            busy = conn.execute("SELECT 1 FROM code_judgments WHERE submission_id = ? AND status IN ('queued', 'running')",
                                (sid,)).fetchone()
            if busy:
                continue
            jid = str(uuid.uuid4())
            conn.execute("INSERT INTO code_judgments (id, submission_id, is_current, reason, status, created_at) "
                         "VALUES (?, ?, 0, 'rejudge', 'queued', ?)", (jid, sid, _now()))
            queue.enqueue(conn, "judge", jid, queue.PRIORITY["rejudge"], user.id if user else None)
            count += 1
    if count:
        queue.service.start()
        queue.service.wake()
    return count


# ─── Judging (queue handler) ─────────────────────────────────────────────────

def _limits(p: Dict[str, Any]) -> J.ProblemLimits:
    return J.ProblemLimits(time_limit_ms=p["time_limit_ms"], memory_mb=p["memory_mb"],
                           output_limit_mb=p["output_limit_mb"], time_factors=p.get("time_factors") or {},
                           input_file=p.get("input_file"), output_file=p.get("output_file"))


def checker_spec(p: Dict[str, Any]) -> J.CheckerSpec:
    c = p["checker"] or {"kind": "tokens"}
    return J.CheckerSpec(kind=c["kind"], options=c.get("options") or {}, source=c.get("source"),
                         language=c.get("language") or "cpp")


def builder_for(p: Optional[Dict[str, Any]]):
    if p and p["kind"] == "function":
        return functions.program_builder(functions.parse_signature(p["signature"]))
    return None


def _empty_answer() -> Path:
    path = paths.runs_dir() / "empty.ans"
    if not path.is_file() or path.stat().st_size:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return path


def judge_problem_tests(p: Dict[str, Any], source: bytes, language: str, tests: List[Dict[str, Any]],
                        worker: int, core: Optional[int], progress_key: Optional[str] = None,
                        keep_outputs: Optional[Path] = None, ignore_answers: bool = False) -> J.Judgment:
    """Runs J.judge on a problem's stored tests (dicts from store.judge_tests); web problems
    go to the browser grader."""
    if p["kind"] == "web":
        from . import web
        if keep_outputs is not None or ignore_answers:
            raise J.JudgeError("Web tests have no outputs to generate: their checks are in the tests.")
        cases = [J.TestCase(name=t["name"], input_path=store.input_path(p["id"], t["id"]), answer_path=None,
                            group=t["group_name"]) for t in tests]
        groups = [J.TestGroup(g["name"], g["points"], g["scoring"]) for g in p["groups"]]
        on_progress = (lambda done, total: queue.set_progress(progress_key, done, total)) if progress_key else None
        return web.judge(source, language, cases, groups, p["time_limit_ms"], p["memory_mb"], progress=on_progress)
    def answer(t):
        if ignore_answers:
            return None   # just run it (answers are being generated)
        if t["answer_sha256"]:
            return store.answer_path(p["id"], t["id"])
        # A custom checker may need no answer (many outputs are right): it still has to run,
        # with an empty answer file. Without a checker of its own a test can't be judged.
        return _empty_answer() if p["checker"]["kind"] == "custom" else None

    cases = [J.TestCase(name=t["name"], input_path=store.input_path(p["id"], t["id"]), answer_path=answer(t),
                        group=t["group_name"]) for t in tests]
    groups = [J.TestGroup(g["name"], g["points"], g["scoring"]) for g in p["groups"]]
    on_progress = (lambda done, total: queue.set_progress(progress_key, done, total)) if progress_key else None
    return J.judge(source, language, cases, groups=groups, checker=checker_spec(p), limits=_limits(p),
                   worker=worker, cpu_core=core, progress=on_progress, program_builder=builder_for(p),
                   keep_outputs=keep_outputs)


def _custom_input_judgment(p: Optional[Dict[str, Any]], source: bytes, language: str, stdin: str,
                           worker: int, core: Optional[int]) -> J.Judgment:
    with tempfile.TemporaryDirectory(dir=settings.UPLOADS_DIR) as tmp:
        path = Path(tmp) / "input.txt"
        path.write_bytes(store.normalize_text(stdin.encode("utf-8"), final_newline=True))
        limits = _limits(p) if p else J.ProblemLimits(time_limit_ms=5000, memory_mb=256)
        if p and p["kind"] == "function":
            sig = functions.parse_signature(p["signature"])
            problems = functions.check_input(stdin, sig, js=language in ("javascript", "typescript"))
            if problems:
                j = J.Judgment(verdict="CE", language=language)
                j.compile_output = "Your input doesn't match the function's parameters: " + "; ".join(problems[:3])
                return j
        return J.judge(source, language, [J.TestCase("input", path, None)], limits=limits, worker=worker,
                       cpu_core=core, program_builder=builder_for(p), excerpt_bytes=PLAYGROUND_EXCERPT)


def handle_judge_job(job: dict, worker: int, core: Optional[int]) -> None:
    jid = job["ref_id"]
    with get_db() as conn:
        j = conn.execute("SELECT * FROM code_judgments WHERE id = ?", (jid,)).fetchone()
        if j is None:
            return  # the submission was deleted meanwhile
        s = dict(conn.execute("SELECT * FROM code_submissions WHERE id = ?", (j["submission_id"],)).fetchone())
        conn.execute("UPDATE code_judgments SET status = 'running' WHERE id = ?", (jid,))
    p = store.get_problem(s["problem_id"]) if s["problem_id"] else None
    source = s["source"].encode("utf-8")
    tests: List[Dict[str, Any]] = []
    fingerprint = None
    try:
        if s["stdin"] is not None or p is None:
            result = _custom_input_judgment(p, source, s["language"], s["stdin"] or "", worker, core)
        else:
            tests = store.judge_tests(p["id"], samples_only=s["kind"] == "run")
            if not tests:
                raise J.JudgeError("This problem has no tests yet." if s["kind"] != "run" else "This problem has no sample tests.")
            fingerprint = store.tests_fingerprint(p, tests)
            result = judge_problem_tests(p, source, s["language"], tests, worker, core, progress_key=jid)
    except (J.JudgeError, LanguageUnavailable, SandboxUnavailable) as exc:
        result = J.Judgment(verdict="IE", language=s["language"], message=str(exc))
    save_judgment(jid, s, p, result, tests, fingerprint, job, worker, core)


def save_judgment(jid: str, s: Dict[str, Any], p: Optional[Dict[str, Any]], result: J.Judgment,
                  tests: List[Dict[str, Any]], fingerprint: Optional[str], job: Optional[dict], worker: int,
                  core: Optional[int]) -> None:
    by_name = {t["name"]: t for t in tests}
    keep_all = s["kind"] in ("playground", "run")
    provenance = {k: v for k, v in result.to_dict().items() if k not in ("tests", "compile_output", "message")}
    provenance.update({"worker": worker, "cpu_core": core, "attempts": job["attempts"] if job else 1,
                       "problem_version": p["version"] if p else None, "tests_sha256": fingerprint})
    with get_db() as conn:
        j = conn.execute("SELECT reason FROM code_judgments WHERE id = ?", (jid,)).fetchone()
        if j is None:
            return
        conn.execute("""UPDATE code_judgments SET status = 'done', verdict = ?, score = ?, max_score = ?,
                            compile_output = ?, message = ?, problem_version = ?, tests_sha256 = ?, provenance = ?,
                            finished_at = ? WHERE id = ?""",
                     (result.verdict, None if result.verdict == "IE" else result.score, result.max_score,
                      result.compile_output[:64_000], result.message, p["version"] if p else None, fingerprint,
                      json.dumps(provenance), _now(), jid))
        conn.execute("DELETE FROM code_test_results WHERE judgment_id = ?", (jid,))
        for pos, t in enumerate(result.tests):
            meta = by_name.get(t.name, {})
            sample = bool(meta.get("is_sample"))
            keep = keep_all or sample or t.verdict not in ("AC", "SK")
            conn.execute("""INSERT INTO code_test_results (judgment_id, position, test_id, name, group_name, is_sample,
                                verdict, score, cpu_ms, wall_ms, memory_kb, exit_code, message, stdout, stderr, runs)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (jid, pos, meta.get("id"), t.name, t.group, int(sample), t.verdict, t.score, t.cpu_ms,
                          t.wall_ms, t.memory_kb, t.exit_code, t.message[:4000],
                          t.stdout if keep else None, t.stderr if keep else None, t.runs))
        if j["reason"] == "rejudge" and result.verdict != "IE":
            conn.execute("UPDATE code_judgments SET is_current = 0 WHERE submission_id = ? AND id != ?", (s["id"], jid))
            conn.execute("UPDATE code_judgments SET is_current = 1 WHERE id = ?", (jid,))


def handle_judge_failure(job: dict, error: str) -> None:
    with get_db() as conn:
        conn.execute("UPDATE code_judgments SET status = 'done', verdict = 'IE', score = NULL, message = ?, "
                     "finished_at = ? WHERE id = ?",
                     (f"The judge could not finish this submission ({error[:300]}). It is not charged.", _now(),
                      job["ref_id"]))


queue.register("judge", handle_judge_job, handle_judge_failure)


# ─── Reading ─────────────────────────────────────────────────────────────────

def get_judgment(jid: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        j = conn.execute("SELECT * FROM code_judgments WHERE id = ?", (jid,)).fetchone()
        if j is None:
            return None
        tests = conn.execute("SELECT * FROM code_test_results WHERE judgment_id = ? ORDER BY position", (jid,)).fetchall()
        job = conn.execute("SELECT id, status FROM code_jobs WHERE ref_id = ? ORDER BY created_at DESC LIMIT 1",
                           (jid,)).fetchone()
    out = dict(j)
    out["provenance"] = json.loads(out["provenance"]) if out["provenance"] else None
    out["is_current"] = bool(out["is_current"])
    out["tests"] = [{**dict(t), "is_sample": bool(t["is_sample"])} for t in tests]
    if out["status"] in ("queued", "running"):
        done = queue.progress(jid)
        out["progress"] = {"done": done[0], "total": done[1]} if done else None
        out["queue_position"] = queue.queue_position(job["id"]) if job and job["status"] == "queued" else 0
    return out


def get_submission(sid: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        s = conn.execute("SELECT * FROM code_submissions WHERE id = ?", (sid,)).fetchone()
        if s is None:
            return None
        js = conn.execute("SELECT id, is_current, reason, status, verdict, score, max_score, problem_version, created_at, "
                          "finished_at FROM code_judgments WHERE submission_id = ? ORDER BY created_at", (sid,)).fetchall()
    out = dict(s)
    out["judgments"] = [{**dict(j), "is_current": bool(j["is_current"])} for j in js]
    current = next((j for j in out["judgments"] if j["is_current"]), None)
    out["current"] = get_judgment(current["id"]) if current else None
    return out


def visible(submission: Dict[str, Any], user) -> bool:
    """Staff see their own and shared submissions, and those made for an assignment of a
    class they teach. (Students read their work through the student routes.)"""
    if (user is None or user.manages_all or submission["owner_id"] in (None, user.id)
            or submission["user_id"] == user.id):
        return True
    if submission.get("assignment_id") and user.is_staff:
        with get_db() as conn:
            return conn.execute("""SELECT 1 FROM assignments a JOIN classes c ON c.id = a.class_id
                                   WHERE a.id = ? AND (c.owner_id = ? OR EXISTS (SELECT 1 FROM class_members m
                                         WHERE m.class_id = c.id AND m.user_id = ? AND m.role = 'teacher'))""",
                                (submission["assignment_id"], user.id, user.id)).fetchone() is not None
    return False
