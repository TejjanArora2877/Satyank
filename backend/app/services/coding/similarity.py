"""Similarity checks of code handed in for one problem (M8).

How it works, so every flag can be explained:
1. Each program becomes a stream of tokens (Pygments). Comments and spacing are dropped,
   every name becomes N, every string S and every number 0, so renaming variables,
   changing literals or reformatting doesn't hide copying. Keywords, built-ins (print,
   len, …) and operators stay as written.
2. Every run of K tokens (a k-gram) is hashed, and winnowing (Schleimer, Wilkerson and
   Aiken, 2003; the method behind MOSS) keeps the smallest hash of every W hashes in a
   row. Two programs that share a run of at least K + W - 1 tokens are sure to share a
   fingerprint.
3. Fingerprints that come from the problem's starter code, or that more than COMMON_SHARE
   of the submissions contain (boilerplate every student writes), are ignored.
4. An inverted index finds the pairs that share fingerprints. A pair's score is the larger
   of the two containments: the share of one program's fingerprints found in the other,
   so a short program copied into a longer one still scores high.
5. Matches with the problem's own reference solutions are reported separately: a leaked
   solution looks like many students copying from one source.

It only flags pairs for a teacher to review. It never changes marks. The same code and
settings always give the same report.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.app.database import get_db
from backend.app.errors import UserFacingError
from backend.app.services.coding import starters, store

ALGORITHM = "winnow-1"
K = 12                    # tokens per k-gram
W = 8                     # winnowing window (hashes)
COMMON_SHARE = 0.4        # a fingerprint in more than this share of submissions is boilerplate
COMMON_MIN_SUBMISSIONS = 10   # below this, nothing counts as boilerplate (a copy ring would hide)
MIN_SHARED = 4            # fewer shared fingerprints than this is never a pair
REPORT_MIN_SCORE = 0.3    # pairs scoring under this aren't listed
MAX_PAIRS = 500
MAX_TOKENS = 60_000       # longer programs are compared on their first MAX_TOKENS tokens
HIGH, MEDIUM = 0.75, 0.5
REFERENCE_FLAG = 0.5      # share of a program found in a reference solution worth showing

REVIEWS = ("open", "cleared", "concern")
MAX_NOTE = 2000

# Languages compared with each other: C with C++, JavaScript with TypeScript
FAMILY = {"c": "c", "cpp": "c", "javascript": "js", "typescript": "js"}
LEXER = {"c": "c", "cpp": "cpp", "java": "java", "python": "python", "javascript": "javascript",
         "typescript": "typescript", "sql": "sql", "csharp": "csharp", "go": "go", "rust": "rust",
         "kotlin": "kotlin", "php": "php", "ruby": "ruby", "r": "r", "bash": "bash", "html": "html",
         "react": "jsx"}


class NotFound(LookupError):
    pass


def settings_used() -> Dict[str, Any]:
    return {"algorithm": ALGORITHM, "k": K, "window": W, "common_share": COMMON_SHARE,
            "common_min_submissions": COMMON_MIN_SUBMISSIONS, "min_shared": MIN_SHARED,
            "report_min_score": REPORT_MIN_SCORE, "high": HIGH, "medium": MEDIUM}


def family(language: str) -> str:
    return FAMILY.get(language, language)


# ─── Tokens and fingerprints ─────────────────────────────────────────────────

def _lexer(language: str):
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound
    try:
        return get_lexer_by_name(LEXER.get(language, language), stripnl=False, ensurenl=False)
    except ClassNotFound:
        return None


def tokens(source: str, language: str) -> List[Tuple[str, int]]:
    """(normalized token, 1-based line) for each token that matters."""
    from pygments.token import Comment, Keyword, Name, Number, String, Text, Whitespace

    text = source.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):
        text = text[1:]
    starts = [i for i, ch in enumerate(text) if ch == "\n"]

    def line(offset: int) -> int:
        return bisect.bisect_right(starts, offset - 1) + 1

    out: List[Tuple[str, int]] = []
    lexer = _lexer(language)
    if lexer is None:          # no lexer: words and symbols
        import re
        for m in re.finditer(r"[A-Za-z_]\w*|\d+(?:\.\d+)?|\S", text):
            tok = m.group(0)
            out.append(("0" if tok[0].isdigit() else tok, line(m.start())))
            if len(out) >= MAX_TOKENS:
                break
        return out
    last_string = False
    for offset, ttype, value in lexer.get_tokens_unprocessed(text):
        if ttype in Comment or ttype in Whitespace or (ttype in Text and not value.strip()):
            continue
        if ttype in String:
            if not last_string:          # a string's pieces (quotes, escapes, parts) are one S
                out.append(("S", line(offset)))
            last_string = True
            continue
        last_string = False
        if ttype in Number:
            norm = "0"
        elif ttype in Name.Builtin or ttype in Keyword:
            norm = value
        elif ttype in Name:
            norm = "N"
        else:
            norm = value.strip()
            if not norm:
                continue
        out.append((norm, line(offset)))
        if len(out) >= MAX_TOKENS:
            break
    return out


def _hash(gram: Sequence[str]) -> int:
    return int.from_bytes(hashlib.blake2b("\x1f".join(gram).encode("utf-8"), digest_size=8).digest(), "big")


def kgram_hashes(toks: List[Tuple[str, int]]) -> List[int]:
    words = [t for t, _ in toks]
    return [_hash(words[i:i + K]) for i in range(len(words) - K + 1)]


def winnow(hashes: List[int]) -> List[Tuple[int, int]]:
    """(hash, k-gram index) kept by robust winnowing: the minimum of each window, the
    rightmost one on ties, recorded once per position."""
    if not hashes:
        return []
    if len(hashes) <= W:
        i = min(range(len(hashes)), key=lambda j: (hashes[j], -j))
        return [(hashes[i], i)]
    out: List[Tuple[int, int]] = []
    last = -1
    for start in range(len(hashes) - W + 1):
        best = start
        for j in range(start, start + W):
            if hashes[j] <= hashes[best]:
                best = j
        if best != last:
            out.append((hashes[best], best))
            last = best
    return out


def readable(source: str, language: str) -> str:
    """The text shown: a web page's files one after another."""
    from . import web
    return web.flatten(source, language) if language in web.LANGUAGES else source


FILE_LEXER = {".html": "html", ".htm": "html", ".css": "css", ".js": "javascript", ".jsx": "jsx",
              ".ts": "typescript", ".tsx": "tsx", ".json": "json", ".svg": "xml"}


def program_tokens(source: str, language: str) -> List[Tuple[str, int]]:
    """Tokens of a program. A web page's files are each read with their own lexer, numbered
    as lines of readable(), so matches point at the right lines of the text shown."""
    from . import web
    if language not in web.LANGUAGES:
        return tokens(source, language)
    try:
        files = web.parse_files(source, language)
    except Exception:  # noqa: BLE001 — not a bundle after all
        return tokens(source, "html")
    if len(files) == 1:
        name, body = next(iter(files.items()))
        return tokens(body, FILE_LEXER.get(Path(name).suffix.lower(), "html"))
    out: List[Tuple[str, int]] = []
    line = 1
    for name, body in sorted(files.items()):
        line += 1                                   # the "/* ── name ── */" line
        for tok, n in tokens(body, FILE_LEXER.get(Path(name).suffix.lower(), "html")):
            out.append((tok, line + n - 1))
        line += body.replace("\r\n", "\n").count("\n") + 1
        if len(out) >= MAX_TOKENS:
            break
    return out[:MAX_TOKENS]


class Program:
    """One submission's tokens and fingerprints."""

    def __init__(self, source: str, language: str):
        self.language = language
        self.toks = program_tokens(source, language)
        self.prints = winnow(kgram_hashes(self.toks))
        self.positions: Dict[int, List[int]] = defaultdict(list)
        for h, i in self.prints:
            self.positions[h].append(i)

    def hashes(self, excluded: Iterable[int] = ()) -> set:
        return set(self.positions) - set(excluded)

    def lines(self, index: int) -> Tuple[int, int]:
        """The lines that k-gram number `index` covers."""
        return self.toks[index][1], self.toks[min(index + K - 1, len(self.toks) - 1)][1]


def all_hashes(source: str, language: str) -> set:
    """Every k-gram hash (not only the winnowed ones): used for starter code, so nothing
    a student got from the starter is ever counted."""
    return set(kgram_hashes(program_tokens(source, language)))


def level(score: float) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


def compare(items: List[Dict[str, Any]], starter_hashes: Dict[str, set], references: List[Dict[str, Any]]
            ) -> Dict[str, Any]:
    """The report for these submissions, given as dicts with id, language and source.
    Pure: no database, so the algorithm is tested on its own."""
    programs = {it["id"]: Program(it["source"], it["language"]) for it in items}
    too_short = sorted(sid for sid, p in programs.items() if not p.prints)
    by_family: Dict[str, List[str]] = defaultdict(list)
    for it in items:
        if programs[it["id"]].prints:
            by_family[family(it["language"])].append(it["id"])

    excluded: set = set()
    for lang, hs in starter_hashes.items():
        excluded |= hs
    common: set = set()
    for fam, ids in by_family.items():
        if len(ids) < COMMON_MIN_SUBMISSIONS:
            continue
        counts = Counter(h for sid in ids for h in programs[sid].hashes())
        common |= {h for h, n in counts.items() if n > COMMON_SHARE * len(ids)}
    excluded |= common

    pairs: List[Dict[str, Any]] = []
    for fam, ids in by_family.items():
        own = {sid: programs[sid].hashes(excluded) for sid in ids}
        index: Dict[int, List[str]] = defaultdict(list)
        for sid in sorted(ids):
            for h in own[sid]:
                index[h].append(sid)
        shared: Counter = Counter()
        for sids in index.values():
            for x in range(len(sids)):
                for y in range(x + 1, len(sids)):
                    shared[(sids[x], sids[y])] += 1
        for (a, b), n in shared.items():
            if n < MIN_SHARED:
                continue
            ca, cb = n / len(own[a]), n / len(own[b])
            score = max(ca, cb)
            if score < REPORT_MIN_SCORE:
                continue
            pairs.append({"a": a, "b": b, "shared": n, "containment_a": round(ca, 4), "containment_b": round(cb, 4),
                          "score": round(score, 4), "jaccard": round(n / (len(own[a]) + len(own[b]) - n), 4)})
    pairs.sort(key=lambda p: (-p["score"], -p["jaccard"], p["a"], p["b"]))
    listed = pairs[:MAX_PAIRS]

    reference_matches = []
    ref_programs = [(r, Program(r["source"], r["language"])) for r in references]
    for sid, prog in sorted(programs.items()):
        mine = prog.hashes(excluded)
        if not mine:
            continue
        best = None
        for r, rp in ref_programs:
            if family(r["language"]) != family(prog.language):
                continue
            share = len(mine & rp.hashes(excluded)) / len(mine)
            if share >= REFERENCE_FLAG and (best is None or share > best["share"]):
                best = {"submission_id": sid, "solution": r["name"], "share": round(share, 4)}
        if best:
            reference_matches.append(best)

    return {"pairs": listed, "pairs_found": len(pairs), "too_short": too_short,
            "compared": sum(len(v) for v in by_family.values()), "common_fingerprints": len(common),
            "reference_matches": reference_matches, "excluded": sorted(excluded)}


def regions(a: Program, b: Program, excluded: Iterable[int]) -> List[Dict[str, List[int]]]:
    """Matching line ranges, side by side: runs of shared fingerprints that appear in the
    same order in both programs."""
    shared = a.hashes(excluded) & b.hashes(excluded)
    matches = sorted({(i, j) for h in shared for i in a.positions[h] for j in b.positions[h]})
    out: List[List[int]] = []
    gap = K + W
    for i, j in matches:
        if out and 0 <= i - out[-1][1] <= gap and 0 < j - out[-1][3] <= gap:
            out[-1][1], out[-1][3] = i, j
        else:
            out.append([i, i, j, j])
    ranges = []
    for ai, aj, bi, bj in out:
        a_lines = (a.lines(ai)[0], a.lines(aj)[1])
        b_lines = (b.lines(bi)[0], b.lines(bj)[1])
        ranges.append({"a": list(a_lines), "b": list(b_lines)})
    # Merge ranges that overlap on both sides
    ranges.sort(key=lambda r: (r["a"][0], r["b"][0]))
    merged: List[Dict[str, List[int]]] = []
    for r in ranges:
        if merged and r["a"][0] <= merged[-1]["a"][1] + 1 and r["b"][0] <= merged[-1]["b"][1] + 1 \
                and r["b"][1] >= merged[-1]["b"][0] - 1:
            m = merged[-1]
            m["a"] = [min(m["a"][0], r["a"][0]), max(m["a"][1], r["a"][1])]
            m["b"] = [min(m["b"][0], r["b"][0]), max(m["b"][1], r["b"][1])]
        else:
            merged.append(r)
    return merged


# ─── Scopes: an assignment's or a code assessment's problem ──────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scope(conn, user, assignment_id: Optional[str], assessment_id: Optional[str], problem_id: str
           ) -> Dict[str, Any]:
    """Checks the teacher may see the scope and the problem is part of it."""
    from backend.app.services import assignments as AS
    from backend.app.services.coding import assessments as CA
    if bool(assignment_id) == bool(assessment_id):
        raise UserFacingError("Choose an assignment or a code assessment.")
    if assignment_id:
        try:
            row = AS._load(conn, assignment_id, user)
        except AS.NotFound:
            raise NotFound(assignment_id)
        if row["kind"] != "coding" or not row["code_assessment_id"]:
            raise UserFacingError("Similarity checks are for coding assignments.")
        code_assessment = row["code_assessment_id"]
    else:
        try:
            CA._load(conn, assessment_id, user)
        except CA.NotFound:
            raise NotFound(assessment_id)
        code_assessment = assessment_id
    if conn.execute("SELECT 1 FROM code_assessment_problems WHERE assessment_id = ? AND problem_id = ?",
                    (code_assessment, problem_id)).fetchone() is None:
        raise NotFound(problem_id)
    return {"assignment_id": assignment_id or None, "assessment_id": assessment_id or None, "problem_id": problem_id}


def _latest_submissions(conn, scope: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each student's latest submission of the problem: the code they ended with."""
    if scope["assignment_id"]:
        rows = conn.execute("""
            SELECT s.id, s.language, s.source, s.created_at, s.user_id AS who, u.display_name AS name
            FROM code_submissions s JOIN users u ON u.id = s.user_id
            WHERE s.assignment_id = ? AND s.problem_id = ? AND s.kind = 'submit'
            ORDER BY s.created_at, s.id""", (scope["assignment_id"], scope["problem_id"])).fetchall()
    else:
        rows = conn.execute("""
            SELECT s.id, s.language, s.source, s.created_at, s.student_key AS who, s.student_name AS name
            FROM code_submissions s
            WHERE s.assessment_id = ? AND s.problem_id = ? AND s.kind = 'graded'
            ORDER BY s.created_at, s.id""", (scope["assessment_id"], scope["problem_id"])).fetchall()
    latest: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        latest[r["who"]] = dict(r)
    return list(latest.values())


def _starters(problem: Dict[str, Any], languages: Iterable[str]) -> Dict[str, set]:
    out = {}
    for lang in sorted(set(languages)):
        try:
            code = starters.for_problem(problem, lang)
        except Exception:  # noqa: BLE001 — no starter for this language
            code = ""
        if code and code.strip():
            out[lang] = all_hashes(code, lang)
    return out


def _scope_filter(scope: Dict[str, Any]) -> Tuple[str, list]:
    if scope["assignment_id"]:
        return "assignment_id = ? AND problem_id = ?", [scope["assignment_id"], scope["problem_id"]]
    return "assessment_id = ? AND problem_id = ?", [scope["assessment_id"], scope["problem_id"]]


def run(user, problem_id: str, assignment_id: Optional[str] = None, assessment_id: Optional[str] = None
        ) -> Dict[str, Any]:
    """Checks the latest code of every student for this problem and stores the report.
    Reviews of pairs from the last report carry over when both submissions are the same."""
    with get_db() as conn:
        scope = _scope(conn, user, assignment_id, assessment_id, problem_id)
        items = _latest_submissions(conn, scope)
        refs = [dict(r) for r in conn.execute(
            "SELECT name, language, source FROM code_solutions WHERE problem_id = ? AND expected = 'AC' "
            "ORDER BY is_main DESC, created_at", (problem_id,))]
    problem = store.get_problem(problem_id, with_sources=False)
    result = compare(items, _starters(problem, [i["language"] for i in items]), refs)
    names = {i["id"]: i["name"] for i in items}
    summary = {"submissions": len(items), "compared": result["compared"], "too_short": len(result["too_short"]),
               "too_short_students": sorted(names[s] or "" for s in result["too_short"]),
               "pairs_found": result["pairs_found"], "pairs_listed": len(result["pairs"]),
               "common_fingerprints": result["common_fingerprints"],
               "reference_matches": [{**m, "student": names[m["submission_id"]]} for m in result["reference_matches"]]}
    rid = uuid.uuid4().hex
    with get_db() as conn:
        where, params = _scope_filter(scope)
        prev = conn.execute(f"SELECT id FROM code_similarity_reports WHERE {where} ORDER BY created_at DESC LIMIT 1",
                            params).fetchone()
        carried = {}
        if prev:
            for r in conn.execute("SELECT a_submission, b_submission, review, note, reviewed_by, reviewed_at "
                                  "FROM code_similarity_pairs WHERE report_id = ? AND review != 'open'", (prev["id"],)):
                carried[(r["a_submission"], r["b_submission"])] = r
        conn.execute("""INSERT INTO code_similarity_reports (id, assignment_id, assessment_id, problem_id, created_by,
                        created_at, settings, summary, excluded) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (rid, scope["assignment_id"], scope["assessment_id"], problem_id, getattr(user, "id", None),
                      _now(), json.dumps(settings_used()), json.dumps(summary),
                      json.dumps([format(h, "016x") for h in result["excluded"]])))
        for pos, p in enumerate(result["pairs"]):
            old = carried.get((p["a"], p["b"]))
            conn.execute("""INSERT INTO code_similarity_pairs (id, report_id, position, a_submission, b_submission,
                            score, jaccard, containment_a, containment_b, shared, review, note, reviewed_by,
                            reviewed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (uuid.uuid4().hex, rid, pos, p["a"], p["b"], p["score"], p["jaccard"], p["containment_a"],
                          p["containment_b"], p["shared"], old["review"] if old else "open",
                          old["note"] if old else "", old["reviewed_by"] if old else None,
                          old["reviewed_at"] if old else None))
        # Keep the last few reports of a scope; older ones only take room
        for old in conn.execute(f"SELECT id FROM code_similarity_reports WHERE {where} ORDER BY created_at DESC "
                                "LIMIT -1 OFFSET 5", params).fetchall():
            conn.execute("DELETE FROM code_similarity_reports WHERE id = ?", (old["id"],))
    return get_report(rid, user)


def _who(conn, submission_id: str) -> Dict[str, Any]:
    # A teacher's upload records the teacher as its user: the student is in student_name
    r = conn.execute("""SELECT s.id, s.language, s.created_at, s.filename, s.user_id, s.student_key,
                               CASE WHEN s.kind = 'graded' THEN COALESCE(s.student_name, s.student_key)
                                    ELSE u.display_name END AS name
                        FROM code_submissions s LEFT JOIN users u ON u.id = s.user_id WHERE s.id = ?""",
                     (submission_id,)).fetchone()
    return dict(r) if r else {"id": submission_id, "name": None}


def _load_report(conn, report_id: str, user) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM code_similarity_reports WHERE id = ?", (report_id,)).fetchone()
    if row is None:
        raise NotFound(report_id)
    _scope(conn, user, row["assignment_id"], row["assessment_id"], row["problem_id"])
    return dict(row)


def _report_dict(conn, row: Dict[str, Any]) -> Dict[str, Any]:
    pairs = []
    for p in conn.execute("SELECT * FROM code_similarity_pairs WHERE report_id = ? ORDER BY position", (row["id"],)):
        pairs.append({"id": p["id"], "a": _who(conn, p["a_submission"]), "b": _who(conn, p["b_submission"]),
                      "score": p["score"], "level": level(p["score"]), "jaccard": p["jaccard"],
                      "containment_a": p["containment_a"], "containment_b": p["containment_b"],
                      "shared": p["shared"], "review": p["review"], "note": p["note"],
                      "reviewed_at": p["reviewed_at"]})
    return {"id": row["id"], "assignment_id": row["assignment_id"], "assessment_id": row["assessment_id"],
            "problem_id": row["problem_id"], "created_at": row["created_at"],
            "settings": json.loads(row["settings"]), "summary": json.loads(row["summary"]), "pairs": pairs}


def get_report(report_id: str, user) -> Dict[str, Any]:
    with get_db() as conn:
        return _report_dict(conn, _load_report(conn, report_id, user))


def latest_report(user, problem_id: str, assignment_id: Optional[str] = None,
                  assessment_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        scope = _scope(conn, user, assignment_id, assessment_id, problem_id)
        where, params = _scope_filter(scope)
        row = conn.execute(f"SELECT * FROM code_similarity_reports WHERE {where} ORDER BY created_at DESC LIMIT 1",
                           params).fetchone()
        return _report_dict(conn, dict(row)) if row else None


def _pair(conn, report_id: str, pair_id: str, user) -> Tuple[Dict[str, Any], Any]:
    report = _load_report(conn, report_id, user)
    p = conn.execute("SELECT * FROM code_similarity_pairs WHERE id = ? AND report_id = ?",
                     (pair_id, report_id)).fetchone()
    if p is None:
        raise NotFound(pair_id)
    return report, p


def pair_detail(report_id: str, pair_id: str, user) -> Dict[str, Any]:
    """Both programs, with the line ranges that match, for a side-by-side view."""
    with get_db() as conn:
        report, p = _pair(conn, report_id, pair_id, user)
        src = {r["id"]: dict(r) for r in conn.execute(
            "SELECT id, language, source FROM code_submissions WHERE id IN (?, ?)", (p["a_submission"], p["b_submission"]))}
        a_who, b_who = _who(conn, p["a_submission"]), _who(conn, p["b_submission"])
    excluded = {int(h, 16) for h in json.loads(report["excluded"])}
    a = src[p["a_submission"]]
    b = src[p["b_submission"]]
    ranges = regions(Program(a["source"], a["language"]), Program(b["source"], b["language"]), excluded)
    return {"id": p["id"], "score": p["score"], "level": level(p["score"]), "jaccard": p["jaccard"],
            "containment_a": p["containment_a"], "containment_b": p["containment_b"], "shared": p["shared"],
            "review": p["review"], "note": p["note"],
            "a": {**a_who, "source": readable(a["source"], a["language"])},
            "b": {**b_who, "source": readable(b["source"], b["language"])}, "regions": ranges}


def review(report_id: str, pair_id: str, user, status: str, note: str = "") -> Dict[str, Any]:
    if status not in REVIEWS:
        raise UserFacingError("Choose open, cleared or concern.")
    note = (note or "").strip()
    if len(note) > MAX_NOTE:
        raise UserFacingError(f"Keep the note under {MAX_NOTE} characters.")
    with get_db() as conn:
        _pair(conn, report_id, pair_id, user)
        conn.execute("UPDATE code_similarity_pairs SET review = ?, note = ?, reviewed_by = ?, reviewed_at = ? "
                     "WHERE id = ?", (status, note, getattr(user, "id", None),
                                      None if status == "open" else _now(), pair_id))
    return {"id": pair_id, "review": status, "note": note}
