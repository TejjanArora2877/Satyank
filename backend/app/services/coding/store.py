"""
The problem bank: problems, their test groups and tests, reference solutions and checks.

Test files live in CODE_WORK_DIR/problems/<problem id>/tests/<test id>.in and .ans, where
only Satyank reads them (never the sandbox: the judge passes each input as stdin). Inputs
and answers are normalized when they are saved (byte-order mark removed, CRLF -> LF, a
final newline added to inputs), so a test written on Windows judges the same everywhere.

`version` counts changes that can change a verdict (tests, groups, limits, checker,
validator, kind, signature, time factors). A problem is "ready" only after validation
passed for its current version and current solutions (see validation.py); any such change
puts it back to "draft".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError

from . import functions, paths, ziputil
from .languages import registry

KINDS = ("stdio", "function", "sql", "web")
DIFFICULTIES = ("", "easy", "medium", "hard")
SCORINGS = ("proportional", "all_or_nothing")
EXPECTED = ("AC", "WA", "TLE", "MLE", "RE", "CE", "FAIL")   # FAIL: anything but AC
BUILTIN_CHECKERS = ("tokens", "exact", "lines", "tokens_ci", "float", "unordered_lines", "unordered_tokens",
                    "json_struct", "sql_resultset")
MAX_TESTS = 500
MAX_TEST_BYTES = 64 * 1024 * 1024
MAX_TESTS_TOTAL_BYTES = 512 * 1024 * 1024
MAX_STATEMENT_CHARS = 100_000
VERSIONED_FIELDS = ("kind", "time_limit_ms", "memory_mb", "output_limit_mb", "input_file", "output_file",
                    "checker", "validator", "time_factors", "signature")


ID_RE = re.compile(r"[0-9A-Za-z-]{1,64}")


class NotFound(Exception):
    """No such problem (or not visible to this user)."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def problem_dir(problem_id: str) -> Path:
    return paths.problems_dir() / problem_id


def tests_dir(problem_id: str) -> Path:
    return problem_dir(problem_id) / "tests"


def _test_file(problem_id: str, test_id: str, ext: str) -> Path:
    if not ID_RE.fullmatch(problem_id or "") or not ID_RE.fullmatch(test_id or ""):
        raise NotFound("No such test.")   # ids are UUIDs: anything else could be a path
    return tests_dir(problem_id) / f"{test_id}{ext}"


def input_path(problem_id: str, test_id: str) -> Path:
    return _test_file(problem_id, test_id, ".in")


def answer_path(problem_id: str, test_id: str) -> Path:
    return _test_file(problem_id, test_id, ".ans")


# ─── Normalization ───────────────────────────────────────────────────────────

def normalize_text(data: bytes, final_newline: bool) -> bytes:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    data = data.replace(b"\r\n", b"\n")
    if final_newline and data and not data.endswith(b"\n"):
        data += b"\n"
    return data


def _write_atomic(path: Path, data: bytes) -> Tuple[int, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return len(data), hashlib.sha256(data).hexdigest()


# ─── Reading ─────────────────────────────────────────────────────────────────

JSON_FIELDS = ("tags", "checker", "validator", "languages", "time_factors", "starter", "signature", "validation")


def _row_to_problem(row) -> Dict[str, Any]:
    p = dict(row)
    for f in JSON_FIELDS:
        p[f] = json.loads(p[f]) if p[f] else ({} if f in ("time_factors", "starter") else [] if f in ("tags", "languages") else None)
    return p


def visible_clause(user) -> Tuple[str, list]:
    if user is None or user.manages_all:
        return "1=1", []
    return "(owner_id = ? OR owner_id IS NULL)", [user.id]


def may_change(user, owner_id: Optional[str]) -> bool:
    return user is None or user.manages_all or owner_id is None or owner_id == user.id


def list_problems(user, query: str = "", kind: str = "") -> List[Dict[str, Any]]:
    where, params = visible_clause(user)
    sql = f"""SELECT p.*, (SELECT COUNT(*) FROM code_tests t WHERE t.problem_id = p.id) AS test_count,
                     (SELECT COUNT(*) FROM code_solutions s WHERE s.problem_id = p.id) AS solution_count
              FROM code_problems p WHERE {where.replace('owner_id', 'p.owner_id')}"""
    if query:
        sql += " AND (p.title LIKE ? OR p.tags LIKE ?)"
        params += [f"%{query}%", f"%{query}%"]
    if kind:
        sql += " AND p.kind = ?"
        params.append(kind)
    sql += " ORDER BY p.updated_at DESC"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        p = _row_to_problem(r)
        p.pop("statement", None)
        p.pop("validation", None)
        out.append(p)
    return out


def get_problem(problem_id: str, user=None, with_sources: bool = True) -> Dict[str, Any]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM code_problems WHERE id = ?", (problem_id,)).fetchone()
        if row is None or (user is not None and not user.manages_all and row["owner_id"] not in (None, user.id)):
            raise NotFound(problem_id)
        groups = conn.execute("SELECT * FROM code_test_groups WHERE problem_id = ? ORDER BY position",
                              (problem_id,)).fetchall()
        tests = conn.execute("SELECT * FROM code_tests WHERE problem_id = ? ORDER BY position", (problem_id,)).fetchall()
        sols = conn.execute("SELECT * FROM code_solutions WHERE problem_id = ? ORDER BY created_at",
                            (problem_id,)).fetchall()
        used = conn.execute("""SELECT a.id, a.title FROM code_assessment_problems ap
                               JOIN code_assessments a ON a.id = ap.assessment_id WHERE ap.problem_id = ?""",
                            (problem_id,)).fetchall()
    p = _row_to_problem(row)
    by_group: Dict[str, list] = {g["id"]: [] for g in groups}
    for t in tests:
        by_group[t["group_id"]].append({
            "id": t["id"], "name": t["name"], "position": t["position"], "input_size": t["input_size"],
            "answer_size": t["answer_size"], "has_answer": t["answer_sha256"] is not None,
        })
    p["groups"] = [{**dict(g), "is_sample": bool(g["is_sample"]), "tests": by_group[g["id"]]} for g in groups]
    p["solutions"] = [{**dict(s), "is_main": bool(s["is_main"]),
                       **({} if with_sources else {"source": None})} for s in sols]
    p["used_in"] = [dict(u) for u in used]
    p["ready"] = is_ready(p)
    return p


def is_ready(p: Dict[str, Any]) -> bool:
    return p["status"] == "ready" and p.get("validated_version") == p["version"]


def read_test(problem_id: str, test_id: str, which: str, limit: int = 0) -> Optional[bytes]:
    # Only a test of this problem: the id comes from a URL, and joined into a path unchecked
    # it could name another problem's files (../other/tests/x)
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM code_tests WHERE id = ? AND problem_id = ?",
                            (test_id, problem_id)).fetchone():
            return None
    path = input_path(problem_id, test_id) if which == "input" else answer_path(problem_id, test_id)
    if not path.is_file():
        return None
    with open(path, "rb") as fh:
        return fh.read(limit) if limit else fh.read()


# ─── Validation of settings ──────────────────────────────────────────────────

def allowed_languages(p: Dict[str, Any]) -> List[str]:
    """The languages a problem can be solved in: its list, else every one that fits its kind."""
    if p["kind"] == "sql":
        return ["sql"]
    if p["kind"] == "web":
        fitting = [lid for lid, lang in registry.all_languages().items() if lang.family == "web"]
    else:
        fitting = functions.LANGUAGES if p["kind"] == "function" else [
            lid for lid, lang in registry.all_languages().items() if lang.family not in ("sql", "web")]
    chosen = [lid for lid in (p.get("languages") or []) if lid in fitting]
    return chosen or list(fitting)


def _clean_settings(data: Dict[str, Any], current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Checks and normalizes the fields of a create or update request (only those given)."""
    out: Dict[str, Any] = {}
    merged = {**(current or {}), **data}
    if "title" in data:
        title = (data["title"] or "").strip()
        if not title:
            raise UserFacingError("Give the problem a title.")
        out["title"] = title[:200]
    if "statement" in data:
        statement = data["statement"] or ""
        if len(statement) > MAX_STATEMENT_CHARS:
            raise UserFacingError("The statement is too long.")
        out["statement"] = statement
    if "difficulty" in data:
        if data["difficulty"] not in DIFFICULTIES:
            raise UserFacingError("Difficulty must be easy, medium or hard.")
        out["difficulty"] = data["difficulty"]
    if "tags" in data:
        out["tags"] = sorted({str(t).strip()[:40] for t in (data["tags"] or []) if str(t).strip()})[:20]
    if "kind" in data:
        if data["kind"] not in KINDS:
            raise UserFacingError("Unknown problem type.")
        out["kind"] = data["kind"]
    for field, lo, hi, what in (("time_limit_ms", 100, 20_000, "The time limit must be between 0.1 and 20 seconds."),
                                ("memory_mb", 16, 2048, "The memory limit must be between 16 MB and 2 GB."),
                                ("output_limit_mb", 1, 256, "The output limit must be between 1 and 256 MB.")):
        if field in data:
            value = data[field]
            if not isinstance(value, (int, float)) or not lo <= value <= hi:
                raise UserFacingError(what)
            out[field] = int(value) if field != "output_limit_mb" else float(value)
    for field in ("input_file", "output_file"):
        if field in data:
            name = (data[field] or "").strip() or None
            if name and (not re.match(r"^[A-Za-z0-9_.-]{1,64}$", name) or name.startswith(".")
                         or name.startswith(functions.RESULT_FILE_PREFIX)):
                raise UserFacingError(f"“{name}” can't be used as a file name.")
            out[field] = name
    if "languages" in data:
        known = registry.all_languages()
        langs = [lid for lid in (data["languages"] or []) if lid in known]
        out["languages"] = list(dict.fromkeys(langs))
    if "time_factors" in data:
        factors = {}
        for lid, f in (data["time_factors"] or {}).items():
            if lid in registry.all_languages() and isinstance(f, (int, float)) and 0.5 <= f <= 20:
                factors[lid] = float(f)
        out["time_factors"] = factors
    if "starter" in data:
        out["starter"] = {lid: str(code)[:64_000] for lid, code in (data["starter"] or {}).items()
                          if lid in registry.all_languages()}
    if "checker" in data:
        out["checker"] = _clean_checker(data["checker"])
    if "validator" in data:
        v = data["validator"]
        if v and (v.get("source") or "").strip():
            if v.get("language") not in registry.all_languages():
                raise UserFacingError("Choose the validator's language.")
            out["validator"] = {"language": v["language"], "source": v["source"][:256_000]}
        else:
            out["validator"] = None
    if "signature" in data:
        if data["signature"] is None:
            out["signature"] = None
        else:
            try:
                out["signature"] = functions.parse_signature(data["signature"]).to_dict()
            except functions.SignatureError as exc:
                raise UserFacingError(str(exc)) from exc
    signature = out["signature"] if "signature" in out else (current or {}).get("signature")
    if merged.get("kind", "stdio") == "function" and not signature:
        raise UserFacingError("A function problem needs the function's signature.")
    return out


def _clean_checker(c: Any) -> Dict[str, Any]:
    if not isinstance(c, dict) or not c.get("kind"):
        raise UserFacingError("Choose how answers are checked.")
    kind = c["kind"]
    if kind == "custom":
        lang = c.get("language") or "cpp"
        if lang not in registry.all_languages() or registry.get(lang).family == "sql":
            raise UserFacingError("Choose the checker's language.")
        if not (c.get("source") or "").strip():
            raise UserFacingError("Paste the custom checker's source.")
        return {"kind": "custom", "language": lang, "source": c["source"][:256_000], "options": {}}
    if kind not in BUILTIN_CHECKERS:
        raise UserFacingError("Unknown checker.")
    from .checkers import OPTIONS

    allowed = OPTIONS.get(kind, {})
    options = {}
    for key, value in (c.get("options") or {}).items():
        if key in allowed:
            try:
                options[key] = allowed[key](value)
            except (TypeError, ValueError) as exc:
                raise UserFacingError(f"The checker option {key} is not valid.") from exc
    return {"kind": kind, "options": options}


def _default_checker(kind: str) -> Dict[str, Any]:
    return {"kind": {"function": "json_struct", "sql": "sql_resultset"}.get(kind, "tokens"), "options": {}}


# ─── Writing problems ────────────────────────────────────────────────────────

def _dump(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def create_problem(data: Dict[str, Any], user) -> Dict[str, Any]:
    kind = data.get("kind") or "stdio"
    fields = _clean_settings({"kind": kind, "title": data.get("title", ""), **data})
    pid = str(uuid.uuid4())
    ts = now()
    row = {
        "id": pid, "owner_id": user.id if user else None, "title": fields["title"],
        "statement": fields.get("statement", ""), "difficulty": fields.get("difficulty", ""),
        "tags": _dump(fields.get("tags", [])), "kind": kind,
        "time_limit_ms": fields.get("time_limit_ms", 5000 if kind == "web" else settings.CODE_DEFAULT_TIME_LIMIT_MS),
        "memory_mb": fields.get("memory_mb", settings.CODE_DEFAULT_MEMORY_MB),
        "output_limit_mb": fields.get("output_limit_mb", float(settings.CODE_MAX_OUTPUT_MB)),
        "input_file": fields.get("input_file"), "output_file": fields.get("output_file"),
        "checker": _dump(fields.get("checker") or _default_checker(kind)),
        "validator": _dump(fields.get("validator")), "languages": _dump(fields.get("languages", [])),
        "time_factors": _dump(fields.get("time_factors", {})), "starter": _dump(fields.get("starter", {})),
        "signature": _dump(fields.get("signature")), "version": 1, "status": "draft",
        "validation": None, "validated_version": None, "created_at": ts, "updated_at": ts,
    }
    with get_db() as conn:
        conn.execute(f"INSERT INTO code_problems ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))
        conn.execute("INSERT INTO code_test_groups (id, problem_id, name, position, points, scoring, is_sample) "
                     "VALUES (?, ?, 'samples', 0, 0, 'proportional', 1)", (str(uuid.uuid4()), pid))
        conn.execute("INSERT INTO code_test_groups (id, problem_id, name, position, points, scoring, is_sample) "
                     "VALUES (?, ?, 'main', 1, 100, 'proportional', 0)", (str(uuid.uuid4()), pid))
    tests_dir(pid).mkdir(parents=True, exist_ok=True)
    return get_problem(pid)


def _bump(conn, problem_id: str) -> None:
    conn.execute("UPDATE code_problems SET version = version + 1, status = 'draft', updated_at = ? WHERE id = ?",
                 (now(), problem_id))


def _unvalidate(conn, problem_id: str) -> None:
    conn.execute("UPDATE code_problems SET status = 'draft', validated_version = NULL, updated_at = ? WHERE id = ?",
                 (now(), problem_id))


def _owned(conn, problem_id: str, user) -> Any:
    row = conn.execute("SELECT * FROM code_problems WHERE id = ?", (problem_id,)).fetchone()
    if row is None or (user is not None and not user.manages_all and row["owner_id"] not in (None, user.id)):
        raise NotFound(problem_id)
    return row


def update_problem(problem_id: str, data: Dict[str, Any], user) -> Dict[str, Any]:
    with get_db() as conn:
        row = _owned(conn, problem_id, user)
        current = _row_to_problem(row)
        fields = _clean_settings(data, current)
        if not fields:
            return get_problem(problem_id)
        changed_versioned = any(f in fields and fields[f] != current.get(f) for f in VERSIONED_FIELDS)
        if "kind" in fields and fields["kind"] != current["kind"] and "checker" not in fields:
            fields["checker"] = _default_checker(fields["kind"])
        sets = {k: (_dump(v) if k in JSON_FIELDS else v) for k, v in fields.items()}
        sets["updated_at"] = now()
        conn.execute(f"UPDATE code_problems SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                     [*sets.values(), problem_id])
        if changed_versioned:
            _bump(conn, problem_id)
    return get_problem(problem_id)


def delete_problem(problem_id: str, user) -> None:
    with get_db() as conn:
        _owned(conn, problem_id, user)
        used = conn.execute("""SELECT a.title FROM code_assessment_problems ap JOIN code_assessments a
                               ON a.id = ap.assessment_id WHERE ap.problem_id = ?""", (problem_id,)).fetchall()
        if used:
            raise UserFacingError("This problem is used in " + ", ".join(f"“{u['title']}”" for u in used)
                                  + ". Remove it from there first.")
        conn.execute("DELETE FROM code_jobs WHERE ref_id = ?", (problem_id,))
        conn.execute("DELETE FROM code_problems WHERE id = ?", (problem_id,))
    shutil.rmtree(problem_dir(problem_id), ignore_errors=True)


def set_ready(problem_id: str, user, ready: bool) -> Dict[str, Any]:
    with get_db() as conn:
        row = _owned(conn, problem_id, user)
        if ready:
            if row["validated_version"] != row["version"]:
                raise UserFacingError("Validate the problem first: it is marked ready only when every check passes.")
            conn.execute("UPDATE code_problems SET status = 'ready', updated_at = ? WHERE id = ?", (now(), problem_id))
        else:
            conn.execute("UPDATE code_problems SET status = 'draft', updated_at = ? WHERE id = ?", (now(), problem_id))
    return get_problem(problem_id)


# ─── Groups ──────────────────────────────────────────────────────────────────

def save_groups(problem_id: str, groups: List[Dict[str, Any]], user) -> Dict[str, Any]:
    """Replaces the list of groups (name, points, scoring, is_sample), keeping tests by group id.
    A group left out must have no tests."""
    if not groups:
        raise UserFacingError("A problem needs at least one test group.")
    names = [str(g.get("name") or "").strip() for g in groups]
    if any(not n or len(n) > 40 for n in names) or len(set(names)) != len(names):
        raise UserFacingError("Every group needs its own name (up to 40 characters).")
    for g in groups:
        if g.get("scoring", "proportional") not in SCORINGS:
            raise UserFacingError("Unknown scoring rule.")
        if not isinstance(g.get("points", 0), (int, float)) or g.get("points", 0) < 0:
            raise UserFacingError("Points can't be negative.")
    if sum(float(g.get("points", 0)) for g in groups) <= 0:
        raise UserFacingError("The groups' points must add up to more than 0.")
    with get_db() as conn:
        _owned(conn, problem_id, user)
        existing = {r["id"]: r for r in conn.execute("SELECT * FROM code_test_groups WHERE problem_id = ?", (problem_id,))}
        keep = {g.get("id") for g in groups if g.get("id") in existing}
        for gid in set(existing) - keep:
            if conn.execute("SELECT 1 FROM code_tests WHERE group_id = ? LIMIT 1", (gid,)).fetchone():
                raise UserFacingError(f"Group “{existing[gid]['name']}” still has tests: move or delete them first.")
            conn.execute("DELETE FROM code_test_groups WHERE id = ?", (gid,))
        # Two passes so renames that swap names don't collide with the UNIQUE constraint
        for gid in keep:
            conn.execute("UPDATE code_test_groups SET name = ? WHERE id = ?", (f"__tmp_{gid}", gid))
        for pos, g in enumerate(groups):
            values = (names[pos], pos, float(g.get("points", 0)), g.get("scoring", "proportional"),
                      1 if g.get("is_sample") else 0)
            if g.get("id") in existing:
                conn.execute("UPDATE code_test_groups SET name = ?, position = ?, points = ?, scoring = ?, is_sample = ? "
                             "WHERE id = ?", (*values, g["id"]))
            else:
                conn.execute("INSERT INTO code_test_groups (id, problem_id, name, position, points, scoring, is_sample) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", (str(uuid.uuid4()), problem_id, *values))
        _bump(conn, problem_id)
    return get_problem(problem_id)


# ─── Tests ───────────────────────────────────────────────────────────────────

def _check_answer(p: Dict[str, Any], name: str, ans: bytes) -> bytes:
    if p["kind"] == "web":
        raise UserFacingError(f"Test {name}: web tests have no expected output: their checks are in the test itself.")
    ans = normalize_text(ans, final_newline=False)
    if len(ans) > MAX_TEST_BYTES:
        raise UserFacingError(f"Test {name}: files are limited to {MAX_TEST_BYTES >> 20} MB.")
    if p["kind"] == "function":
        sig = functions.parse_signature(p["signature"])
        try:
            return functions.canonical_answer(ans.decode("utf-8"), sig).encode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise UserFacingError(f"Test {name}: {exc}") from exc
    if p["kind"] == "sql":
        try:
            data = json.loads(ans.decode("utf-8"))
            ok = isinstance(data, dict) and isinstance(data.get("rows"), list)
        except (ValueError, UnicodeDecodeError):
            ok = False
        if not ok:
            raise UserFacingError(f"Test {name}: the expected result must be JSON with columns and rows "
                                  "(generate it from the reference solution).")
    return ans


def _check_test_data(p: Dict[str, Any], name: str, inp: bytes, ans: Optional[bytes]) -> Tuple[bytes, Optional[bytes]]:
    """Normalized (input, answer); raises UserFacingError for data that doesn't fit the problem."""
    inp = normalize_text(inp, final_newline=True)
    if len(inp) > MAX_TEST_BYTES:
        raise UserFacingError(f"Test {name}: files are limited to {MAX_TEST_BYTES >> 20} MB.")
    if p["kind"] == "web":
        from . import web
        try:
            web.validate_spec(inp.decode("utf-8"))
        except (UnicodeDecodeError, web.SpecError) as exc:
            raise UserFacingError(f"Test {name}: the test {exc}.") from exc
        if ans and ans.strip():
            raise UserFacingError(f"Test {name}: web tests have no expected output: their checks are in the test itself.")
        return inp, None
    if p["kind"] == "function":
        sig = functions.parse_signature(p["signature"])
        js = any(lang in ("javascript", "typescript") for lang in allowed_languages(p))
        try:
            text = inp.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UserFacingError(f"Test {name}: the input is not UTF-8 text.") from exc
        problems = functions.check_input(text, sig, js)
        if problems:
            raise UserFacingError(f"Test {name}: " + "; ".join(problems[:3]))
    return inp, (_check_answer(p, name, ans) if ans is not None else None)


def _next_name(conn, problem_id: str) -> str:
    names = {r["name"] for r in conn.execute("SELECT name FROM code_tests WHERE problem_id = ?", (problem_id,))}
    n = len(names) + 1
    while f"{n:02d}" in names:
        n += 1
    return f"{n:02d}"


def _group_id(conn, problem_id: str, group: Optional[str]) -> str:
    if group:
        row = conn.execute("SELECT id FROM code_test_groups WHERE problem_id = ? AND (id = ? OR name = ?)",
                           (problem_id, group, group)).fetchone()
        if row is None:
            raise UserFacingError(f"There is no test group “{group}”.")
        return row["id"]
    row = conn.execute("SELECT id FROM code_test_groups WHERE problem_id = ? AND is_sample = 0 ORDER BY position LIMIT 1",
                       (problem_id,)).fetchone() or conn.execute(
        "SELECT id FROM code_test_groups WHERE problem_id = ? ORDER BY position LIMIT 1", (problem_id,)).fetchone()
    return row["id"]


def _insert_test(conn, p, group_id: str, name: str, inp: bytes, ans: Optional[bytes]) -> str:
    count = conn.execute("SELECT COUNT(*) FROM code_tests WHERE problem_id = ?", (p["id"],)).fetchone()[0]
    if count >= MAX_TESTS:
        raise UserFacingError(f"A problem can have at most {MAX_TESTS} tests.")
    if conn.execute("SELECT 1 FROM code_tests WHERE problem_id = ? AND name = ?", (p["id"], name)).fetchone():
        raise UserFacingError(f"There is already a test called {name}.")
    tid = str(uuid.uuid4())
    in_size, in_hash = _write_atomic(input_path(p["id"], tid), inp)
    ans_size = ans_hash = None
    if ans is not None:
        ans_size, ans_hash = _write_atomic(answer_path(p["id"], tid), ans)
    position = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM code_tests WHERE problem_id = ?",
                            (p["id"],)).fetchone()[0]
    conn.execute("INSERT INTO code_tests (id, problem_id, group_id, position, name, input_size, input_sha256, "
                 "answer_size, answer_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (tid, p["id"], group_id, position, name, in_size, in_hash, ans_size, ans_hash, now()))
    return tid


def add_test(problem_id: str, user, inp: bytes, ans: Optional[bytes], group: Optional[str] = None,
             name: Optional[str] = None) -> Dict[str, Any]:
    with get_db() as conn:
        p = _row_to_problem(_owned(conn, problem_id, user))
        name = (name or "").strip()[:40] or _next_name(conn, problem_id)
        inp, ans = _check_test_data(p, name, inp, ans)
        _insert_test(conn, p, _group_id(conn, problem_id, group), name, inp, ans)
        _bump(conn, problem_id)
    return get_problem(problem_id)


def update_test(problem_id: str, test_id: str, user, inp: Optional[bytes] = None, ans: Optional[bytes] = None,
                group: Optional[str] = None, clear_answer: bool = False) -> Dict[str, Any]:
    with get_db() as conn:
        p = _row_to_problem(_owned(conn, problem_id, user))
        t = conn.execute("SELECT * FROM code_tests WHERE id = ? AND problem_id = ?", (test_id, problem_id)).fetchone()
        if t is None:
            raise NotFound(test_id)
        if inp is not None or ans is not None:
            cur_in = inp if inp is not None else input_path(problem_id, test_id).read_bytes()
            cur_ans = ans if ans is not None else (None if clear_answer else read_test(problem_id, test_id, "answer"))
            new_in, new_ans = _check_test_data(p, t["name"], cur_in, cur_ans)
            in_size, in_hash = _write_atomic(input_path(problem_id, test_id), new_in)
            conn.execute("UPDATE code_tests SET input_size = ?, input_sha256 = ? WHERE id = ?", (in_size, in_hash, test_id))
            if new_ans is not None:
                a_size, a_hash = _write_atomic(answer_path(problem_id, test_id), new_ans)
                conn.execute("UPDATE code_tests SET answer_size = ?, answer_sha256 = ? WHERE id = ?", (a_size, a_hash, test_id))
        if clear_answer and ans is None:
            answer_path(problem_id, test_id).unlink(missing_ok=True)
            conn.execute("UPDATE code_tests SET answer_size = NULL, answer_sha256 = NULL WHERE id = ?", (test_id,))
        if group is not None:
            conn.execute("UPDATE code_tests SET group_id = ? WHERE id = ?", (_group_id(conn, problem_id, group), test_id))
        _bump(conn, problem_id)
    return get_problem(problem_id)


def delete_tests(problem_id: str, test_ids: List[str], user) -> Dict[str, Any]:
    with get_db() as conn:
        _owned(conn, problem_id, user)
        for tid in test_ids:
            if conn.execute("DELETE FROM code_tests WHERE id = ? AND problem_id = ?", (tid, problem_id)).rowcount:
                input_path(problem_id, tid).unlink(missing_ok=True)
                answer_path(problem_id, tid).unlink(missing_ok=True)
        _bump(conn, problem_id)
    return get_problem(problem_id)


def reorder_tests(problem_id: str, test_ids: List[str], user) -> Dict[str, Any]:
    with get_db() as conn:
        _owned(conn, problem_id, user)
        current = [r["id"] for r in conn.execute("SELECT id FROM code_tests WHERE problem_id = ? ORDER BY position",
                                                 (problem_id,))]
        if sorted(current) != sorted(test_ids):
            raise UserFacingError("The list of tests changed; reload the page.")
        for pos, tid in enumerate(test_ids):
            conn.execute("UPDATE code_tests SET position = ? WHERE id = ?", (pos, tid))
        _bump(conn, problem_id)
    return get_problem(problem_id)


# ZIP layouts: name.in + name.out|name.ans|name.a; HackerRank input/input00.txt +
# output/output00.txt; Polygon tests/01 + tests/01.a. A top folder other than input/output
# or tests names the test group ("samples/1.in" -> group samples).

def _pair_entries(entries: List[ziputil.Entry]) -> List[Tuple[str, Optional[str], ziputil.Entry, Optional[ziputil.Entry]]]:
    import re

    inputs: Dict[Tuple[Optional[str], str], ziputil.Entry] = {}
    answers: Dict[Tuple[Optional[str], str], ziputil.Entry] = {}
    for e in entries:
        parts = e.path.split("/")
        folder = "/".join(parts[:-1])
        name = parts[-1]
        low_folder = folder.lower()
        m = re.match(r"^(input|output)(\d+)\.txt$", name, re.IGNORECASE)
        if m and low_folder.split("/")[-1:] in (["input"], ["output"]):
            group = "/".join(folder.split("/")[:-1]) or None
            key = (group, m.group(2))
            (inputs if m.group(1).lower() == "input" else answers)[key] = e
            continue
        stem, ext = os.path.splitext(name)
        group = folder or None
        if group and group.lower() == "tests":
            group = None
        if ext.lower() in (".in", ".input"):
            inputs[(group, stem)] = e
        elif ext.lower() in (".out", ".ans", ".a", ".output", ".answer"):
            answers[(group, stem)] = e
        elif ext == "" and stem.isdigit():
            inputs[(group, stem)] = e
    pairs = []
    for key in sorted(inputs, key=lambda k: (k[0] or "", ziputil.natural_key(k[1]))):
        pairs.append((key[1], key[0], inputs[key], answers.get(key)))
    return pairs


def import_tests_zip(problem_id: str, zip_path: Path, user, replace: bool) -> Dict[str, Any]:
    work = settings.UPLOADS_DIR / f"tests_{uuid.uuid4().hex}"
    try:
        entries = ziputil.extract(zip_path, work, max_files=2 * MAX_TESTS + 20,
                                  max_total_bytes=MAX_TESTS_TOTAL_BYTES, max_file_bytes=MAX_TEST_BYTES)
        pairs = _pair_entries(entries)
        if not pairs:
            raise UserFacingError("No tests found. Name them like 01.in and 01.out (or 01.ans), or use "
                                  "HackerRank's input/input00.txt and output/output00.txt.")
        with get_db() as conn:
            p = _row_to_problem(_owned(conn, problem_id, user))
            groups = {r["name"].lower(): r["id"] for r in conn.execute(
                "SELECT id, name FROM code_test_groups WHERE problem_id = ?", (problem_id,))}
            prepared = []
            for stem, group, ein, eans in pairs:
                name = (f"{group}-{stem}" if group else stem)[:40]
                inp, ans = _check_test_data(p, name, ein.file.read_bytes(), eans.file.read_bytes() if eans else None)
                prepared.append((name, group, inp, ans))
            if replace:
                old = [r["id"] for r in conn.execute("SELECT id FROM code_tests WHERE problem_id = ?", (problem_id,))]
                conn.execute("DELETE FROM code_tests WHERE problem_id = ?", (problem_id,))
                taken = set()
            else:
                old = []
                taken = {r["name"] for r in conn.execute("SELECT name FROM code_tests WHERE problem_id = ?", (problem_id,))}
            renamed = []
            for name, group, inp, ans in prepared:
                unique, n = name, 2
                while unique in taken:
                    unique, n = f"{name[:36]}-{n}", n + 1
                taken.add(unique)
                renamed.append((unique, group, inp, ans))
            prepared = renamed
            default_group = _group_id(conn, problem_id, None)
            for name, group, inp, ans in prepared:
                gid = default_group
                if group:
                    key = group.lower()
                    if key not in groups and "sample" in key and "samples" in groups:
                        key = "samples"
                    if key not in groups:
                        position = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM code_test_groups "
                                                "WHERE problem_id = ?", (problem_id,)).fetchone()[0]
                        groups[key] = str(uuid.uuid4())
                        conn.execute("INSERT INTO code_test_groups (id, problem_id, name, position, points, scoring, "
                                     "is_sample) VALUES (?, ?, ?, ?, 0, 'proportional', ?)",
                                     (groups[key], problem_id, group[:40], position, 1 if "sample" in key else 0))
                    gid = groups[key]
                _insert_test(conn, p, gid, name, inp, ans)
            _bump(conn, problem_id)
        for tid in old:
            input_path(problem_id, tid).unlink(missing_ok=True)
            answer_path(problem_id, tid).unlink(missing_ok=True)
    finally:
        ziputil.remove_tree(work)
    return get_problem(problem_id)


def set_answers(problem_id: str, answers: Dict[str, bytes], expected_version: int) -> None:
    """Stores generated answers (test id -> answer) if the problem hasn't changed meanwhile."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM code_problems WHERE id = ?", (problem_id,)).fetchone()
        if row is None or row["version"] != expected_version:
            raise UserFacingError("The problem changed while its answers were being generated; generate them again.")
        p = _row_to_problem(row)
        for tid, data in answers.items():
            name = conn.execute("SELECT name FROM code_tests WHERE id = ?", (tid,)).fetchone()["name"]
            ans = _check_answer(p, name, data)
            size, digest = _write_atomic(answer_path(problem_id, tid), ans)
            conn.execute("UPDATE code_tests SET answer_size = ?, answer_sha256 = ? WHERE id = ?", (size, digest, tid))
        _bump(conn, problem_id)


# ─── Solutions ───────────────────────────────────────────────────────────────

def save_solution(problem_id: str, user, data: Dict[str, Any], solution_id: Optional[str] = None) -> Dict[str, Any]:
    name = (data.get("name") or "").strip()[:80] or "Solution"
    lang = data.get("language")
    source = data.get("source") or ""
    expected = data.get("expected") or "AC"
    if lang not in registry.all_languages():
        raise UserFacingError("Choose the solution's language.")
    if expected not in EXPECTED:
        raise UserFacingError("Unknown expected verdict.")
    if not source.strip():
        raise UserFacingError("The solution is empty.")
    if len(source.encode("utf-8")) > settings.CODE_MAX_SOURCE_KB * 1024:
        raise UserFacingError(f"The solution is larger than {settings.CODE_MAX_SOURCE_KB} KB.")
    is_main = bool(data.get("is_main")) and expected == "AC"
    with get_db() as conn:
        p = _row_to_problem(_owned(conn, problem_id, user))
        if lang not in allowed_languages(p) and expected == "AC":
            raise UserFacingError("A correct solution must be in one of the problem's languages.")
        if is_main:
            conn.execute("UPDATE code_solutions SET is_main = 0 WHERE problem_id = ?", (problem_id,))
        elif not conn.execute("SELECT 1 FROM code_solutions WHERE problem_id = ? AND is_main = 1 AND id != ?",
                              (problem_id, solution_id or "")).fetchone() and expected == "AC":
            is_main = True  # the first correct solution is the main one
        if solution_id:
            if not conn.execute("UPDATE code_solutions SET name = ?, language = ?, source = ?, expected = ?, is_main = ? "
                                "WHERE id = ? AND problem_id = ?",
                                (name, lang, source, expected, int(is_main), solution_id, problem_id)).rowcount:
                raise NotFound(solution_id)
        else:
            conn.execute("INSERT INTO code_solutions (id, problem_id, name, language, source, expected, is_main, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (str(uuid.uuid4()), problem_id, name, lang, source, expected, int(is_main), now()))
        _unvalidate(conn, problem_id)
    return get_problem(problem_id)


def delete_solution(problem_id: str, solution_id: str, user) -> Dict[str, Any]:
    with get_db() as conn:
        _owned(conn, problem_id, user)
        conn.execute("DELETE FROM code_solutions WHERE id = ? AND problem_id = ?", (solution_id, problem_id))
        if not conn.execute("SELECT 1 FROM code_solutions WHERE problem_id = ? AND is_main = 1", (problem_id,)).fetchone():
            first = conn.execute("SELECT id FROM code_solutions WHERE problem_id = ? AND expected = 'AC' "
                                 "ORDER BY created_at LIMIT 1", (problem_id,)).fetchone()
            if first:
                conn.execute("UPDATE code_solutions SET is_main = 1 WHERE id = ?", (first["id"],))
        _unvalidate(conn, problem_id)
    return get_problem(problem_id)


# ─── For the judge ───────────────────────────────────────────────────────────

def tests_fingerprint(p: Dict[str, Any], tests: List[Any]) -> str:
    """sha256 over everything about the tests that decides a verdict."""
    h = hashlib.sha256()
    h.update(json.dumps({"checker": p["checker"], "kind": p["kind"], "signature": p.get("signature"),
                         "limits": [p["time_limit_ms"], p["memory_mb"], p["output_limit_mb"], p.get("input_file"),
                                    p.get("output_file"), p.get("time_factors")],
                         "groups": [(g["name"], g["points"], g["scoring"]) for g in p["groups"]]},
                        sort_keys=True).encode())
    for t in tests:
        h.update(f"{t['group_name']}\0{t['name']}\0{t['input_sha256']}\0{t['answer_sha256']}\0".encode())
    return h.hexdigest()


def judge_tests(problem_id: str, samples_only: bool = False) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("""SELECT t.*, g.name AS group_name, g.is_sample FROM code_tests t
                               JOIN code_test_groups g ON g.id = t.group_id
                               WHERE t.problem_id = ? ORDER BY g.position, t.position""", (problem_id,)).fetchall()
    tests = [dict(r) for r in rows]
    if samples_only:
        tests = [t for t in tests if t["is_sample"]]
    return tests


def add_tests_bulk(problem_id: str, user, items: List[Tuple[str, str, bytes, Optional[bytes]]]) -> None:
    """Adds tests in one transaction: (group name, test name, input, answer)."""
    with get_db() as conn:
        p = _row_to_problem(_owned(conn, problem_id, user))
        prepared = [(g, n, *_check_test_data(p, n, i, a)) for g, n, i, a in items]
        for group, name, inp, ans in prepared:
            _insert_test(conn, p, _group_id(conn, problem_id, group), name, inp, ans)
        _bump(conn, problem_id)
