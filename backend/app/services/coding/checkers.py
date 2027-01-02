"""
Built-in output checkers: decide whether a program's output answers a test.

Every checker first normalizes both texts the same way: a UTF-8 byte order mark is removed
and CRLF (and a lone CR) becomes LF, so the same program gets the same verdict on Windows,
Linux and macOS whatever line endings the test files or the program use.

    exact            identical text, except a missing newline at the very end
    lines            line by line, trailing spaces on a line and blank lines at the end ignored
    tokens           the default: the same words in the same order, any whitespace between them
    tokens_ci        tokens, ignoring letter case
    float            tokens; numbers match within abs_tol or rel_tol of the expected value
    unordered_lines  the same lines in any order
    unordered_tokens the same tokens in any order
    json_struct      the same JSON value (function problems); options: float_abs, float_rel, unordered

Custom checkers are programs run in the sandbox (judge.py); this module only reads their
testlib-style result.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

BOM = b"\xef\xbb\xbf"
SHOW = 40  # characters of a token shown in a message


@dataclass
class CheckResult:
    accepted: bool
    score: float = 1.0        # 0..1; only custom checkers give partial credit
    message: str = ""

    @staticmethod
    def ok(message: str = "") -> "CheckResult":
        return CheckResult(True, 1.0, message)

    @staticmethod
    def wrong(message: str) -> "CheckResult":
        return CheckResult(False, 0.0, message)


def normalize(data: bytes) -> bytes:
    if data.startswith(BOM):
        data = data[len(BOM):]
    if b"\r" in data:
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return data


def _show(token: bytes) -> str:
    text = token.decode("utf-8", errors="replace")
    return text if len(text) <= SHOW else text[:SHOW] + "…"


def _lines(data: bytes) -> List[bytes]:
    lines = [line.rstrip(b" \t\f\v") for line in data.split(b"\n")]
    while lines and lines[-1] == b"":
        lines.pop()
    return lines


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


# ─── Checkers ────────────────────────────────────────────────────────────────

def check_exact(expected: bytes, output: bytes, **_) -> CheckResult:
    e, o = normalize(expected), normalize(output)
    if e.endswith(b"\n") != o.endswith(b"\n"):
        e, o = e.rstrip(b"\n") + b"\n", o.rstrip(b"\n") + b"\n"
    if e == o:
        return CheckResult.ok()
    e_lines, o_lines = e.split(b"\n"), o.split(b"\n")
    for i, (a, b) in enumerate(zip(e_lines, o_lines), start=1):
        if a != b:
            hint = " (they differ only in spaces)" if a.strip() == b.strip() else ""
            return CheckResult.wrong(f"Line {i} differs{hint}: expected “{_show(a)}”, got “{_show(b)}”.")
    return CheckResult.wrong(f"Expected {len(e_lines) - 1} lines, got {len(o_lines) - 1}.")


def check_lines(expected: bytes, output: bytes, **_) -> CheckResult:
    e, o = _lines(normalize(expected)), _lines(normalize(output))
    for i, (a, b) in enumerate(zip(e, o), start=1):
        if a != b:
            hint = " (they differ only in spaces)" if a.split() == b.split() else ""
            return CheckResult.wrong(f"Line {i} differs{hint}: expected “{_show(a)}”, got “{_show(b)}”.")
    if len(e) != len(o):
        return CheckResult.wrong(f"Expected {len(e)} lines, got {len(o)}.")
    return CheckResult.ok()


def _compare_tokens(e: List[bytes], o: List[bytes], equal: Callable[[bytes, bytes], Optional[str]]) -> CheckResult:
    for i, (a, b) in enumerate(zip(e, o), start=1):
        problem = equal(a, b)
        if problem is not None:
            return CheckResult.wrong(f"The {_ordinal(i)} value differs: {problem}.")
    if len(o) < len(e):
        return CheckResult.wrong(f"The output ends early: expected {len(e)} values, got {len(o)}.")
    if len(o) > len(e):
        return CheckResult.wrong(f"The output has extra values: expected {len(e)}, got {len(o)} "
                                 f"(the first extra one is “{_show(o[len(e)])}”).")
    return CheckResult.ok()


def _plain_equal(a: bytes, b: bytes) -> Optional[str]:
    return None if a == b else f"expected “{_show(a)}”, got “{_show(b)}”"


def check_tokens(expected: bytes, output: bytes, **_) -> CheckResult:
    return _compare_tokens(normalize(expected).split(), normalize(output).split(), _plain_equal)


def check_tokens_ci(expected: bytes, output: bytes, **_) -> CheckResult:
    def equal(a: bytes, b: bytes) -> Optional[str]:
        if a == b:
            return None
        if a.decode("utf-8", "replace").casefold() == b.decode("utf-8", "replace").casefold():
            return None
        return f"expected “{_show(a)}”, got “{_show(b)}”"
    return _compare_tokens(normalize(expected).split(), normalize(output).split(), equal)


# A number as people write it: no hex, no underscores (Python's float() would take "1_0").
NUMBER = re.compile(rb"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
SPECIAL = {b"nan": math.nan, b"+nan": math.nan, b"-nan": math.nan,
           b"inf": math.inf, b"+inf": math.inf, b"infinity": math.inf, b"+infinity": math.inf,
           b"-inf": -math.inf, b"-infinity": -math.inf}


def parse_number(token: bytes) -> Optional[float]:
    if NUMBER.match(token):
        try:
            return float(token)
        except (ValueError, OverflowError):
            return None
    return SPECIAL.get(token.lower())


def numbers_match(expected: float, got: float, abs_tol: float, rel_tol: float) -> bool:
    if math.isnan(expected) or math.isnan(got):
        return math.isnan(expected) and math.isnan(got)
    if math.isinf(expected) or math.isinf(got):
        return expected == got
    diff = abs(expected - got)
    # The small slack absorbs the rounding of the tolerance itself (1e-6 is not exact in binary)
    return diff <= abs_tol * (1 + 1e-9) or diff <= rel_tol * abs(expected) * (1 + 1e-9)


def check_float(expected: bytes, output: bytes, abs_tol: float = 1e-6, rel_tol: float = 1e-6, **_) -> CheckResult:
    def equal(a: bytes, b: bytes) -> Optional[str]:
        ea = parse_number(a)
        if ea is None:
            return _plain_equal(a, b)
        gb = parse_number(b)
        if gb is None:
            return f"expected the number {_show(a)}, got “{_show(b)}”"
        if numbers_match(ea, gb, abs_tol, rel_tol):
            return None
        return f"expected {_show(a)}, got {_show(b)} (allowed error {abs_tol:g} absolute or {rel_tol:g} relative)"
    return _compare_tokens(normalize(expected).split(), normalize(output).split(), equal)


def _multiset_result(e: Counter, o: Counter, what: str) -> CheckResult:
    if e == o:
        return CheckResult.ok()
    missing = e - o
    extra = o - e
    parts = []
    if missing:
        item = next(iter(missing))
        parts.append(f"missing “{_show(item)}”" + (f" and {sum(missing.values()) - 1} more" if sum(missing.values()) > 1 else ""))
    if extra:
        item = next(iter(extra))
        parts.append(f"unexpected “{_show(item)}”" + (f" and {sum(extra.values()) - 1} more" if sum(extra.values()) > 1 else ""))
    return CheckResult.wrong(f"The {what} differ (order doesn't matter): " + "; ".join(parts) + ".")


def check_unordered_lines(expected: bytes, output: bytes, **_) -> CheckResult:
    e = [line for line in _lines(normalize(expected)) if line]
    o = [line for line in _lines(normalize(output)) if line]
    return _multiset_result(Counter(e), Counter(o), "lines")


def check_unordered_tokens(expected: bytes, output: bytes, **_) -> CheckResult:
    return _multiset_result(Counter(normalize(expected).split()), Counter(normalize(output).split()), "values")


# ─── JSON (function problems) ────────────────────────────────────────────────

def _json_load(data: bytes) -> Any:
    def reject_constant(name):
        return {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}[name]
    return json.loads(normalize(data).decode("utf-8"), parse_constant=reject_constant)


def _describe(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, allow_nan=True)
    return text if len(text) <= 80 else text[:80] + "…"


def _json_equal(e: Any, o: Any, path: str, opts: Dict[str, Any]) -> Optional[str]:
    if isinstance(e, bool) or isinstance(o, bool):
        if type(e) is not type(o) or e != o:
            return f"{path or 'the result'}: expected {_describe(e)}, got {_describe(o)}"
        return None
    if isinstance(e, (int, float)) and isinstance(o, (int, float)):
        if isinstance(e, int) and isinstance(o, int):
            return None if e == o else f"{path or 'the result'}: expected {e}, got {o}"
        if numbers_match(float(e), float(o), opts["float_abs"], opts["float_rel"]):
            return None
        return f"{path or 'the result'}: expected {_describe(e)}, got {_describe(o)}"
    if type(e) is not type(o):
        return f"{path or 'the result'}: expected {_describe(e)}, got {_describe(o)}"
    if isinstance(e, list):
        if opts["unordered"] and not path:
            key = lambda v: json.dumps(v, sort_keys=True)  # noqa: E731
            e, o = sorted(e, key=key), sorted(o, key=key)
        if len(e) != len(o):
            return f"{path or 'the result'}: expected {len(e)} items, got {len(o)}"
        for i, (a, b) in enumerate(zip(e, o)):
            problem = _json_equal(a, b, f"{path}[{i}]", opts)
            if problem:
                return problem
        return None
    if isinstance(e, dict):
        if set(e) != set(o):
            return f"{path or 'the result'}: expected the keys {sorted(e)}, got {sorted(o)}"
        for k in e:
            problem = _json_equal(e[k], o[k], f"{path}.{k}", opts)
            if problem:
                return problem
        return None
    return None if e == o else f"{path or 'the result'}: expected {_describe(e)}, got {_describe(o)}"


def check_json_struct(expected: bytes, output: bytes, float_abs: float = 1e-6, float_rel: float = 1e-6,
                      unordered: bool = False, **_) -> CheckResult:
    try:
        e = _json_load(expected)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"The expected answer is not valid JSON: {exc}") from exc
    try:
        o = _json_load(output)
    except (ValueError, UnicodeDecodeError):
        return CheckResult.wrong("The function's result could not be read.")
    problem = _json_equal(e, o, "", {"float_abs": float_abs, "float_rel": float_rel, "unordered": unordered})
    return CheckResult.ok() if problem is None else CheckResult.wrong(problem[0].upper() + problem[1:] + ".")


def _sql_cell_equal(e: Any, o: Any, opts: Dict[str, Any]) -> bool:
    if e is None or o is None:
        return e is None and o is None
    if isinstance(e, (int, float)) and isinstance(o, (int, float)) and not isinstance(e, bool) and not isinstance(o, bool):
        if isinstance(e, int) and isinstance(o, int):
            return e == o
        return numbers_match(float(e), float(o), opts["float_abs"], opts["float_rel"])
    return type(e) is type(o) and e == o


def _sql_row_key(row: List[Any]) -> str:
    # Sorting key for unordered comparison: floats rounded so tiny differences sort together
    return json.dumps([round(v, 6) if isinstance(v, float) else v for v in row], ensure_ascii=False,
                      allow_nan=True, sort_keys=True, default=str)


def check_sql_resultset(expected: bytes, output: bytes, ordered: bool = False, check_names: bool = False,
                        float_abs: float = 1e-6, float_rel: float = 1e-6, **_) -> CheckResult:
    """Compares query results ({"columns": [...], "rows": [[...]]}): the same number of columns
    (and the same names, case ignored, if check_names), the same rows, in order if ordered."""
    try:
        e = _json_load(expected)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"The expected result is not valid JSON: {exc}") from exc
    if not isinstance(e, dict) or "rows" not in e:
        raise ValueError("The expected result has no rows.")
    try:
        o = _json_load(output)
    except (ValueError, UnicodeDecodeError):
        return CheckResult.wrong("The query's result could not be read.")
    if not isinstance(o, dict) or not isinstance(o.get("rows"), list):
        return CheckResult.wrong("The query returned no rows (the last statement must be a query, such as SELECT).")
    e_cols, o_cols = e.get("columns") or [], o.get("columns") or []
    if len(e_cols) != len(o_cols):
        return CheckResult.wrong(f"Expected {len(e_cols)} column(s), got {len(o_cols)}.")
    if check_names:
        for i, (a, b) in enumerate(zip(e_cols, o_cols)):
            if str(a).lower() != str(b).lower():
                return CheckResult.wrong(f"Column {i + 1}: expected the name {a!r}, got {b!r}.")
    e_rows, o_rows = e["rows"], o["rows"]
    if len(e_rows) != len(o_rows):
        return CheckResult.wrong(f"Expected {len(e_rows)} row(s), got {len(o_rows)}.")
    if not ordered:
        e_rows, o_rows = sorted(e_rows, key=_sql_row_key), sorted(o_rows, key=_sql_row_key)
    opts = {"float_abs": float_abs, "float_rel": float_rel}
    for i, (er, orow) in enumerate(zip(e_rows, o_rows)):
        if len(er) != len(orow) or not all(_sql_cell_equal(a, b, opts) for a, b in zip(er, orow)):
            where = f"Row {i + 1}" if ordered else "A row"
            return CheckResult.wrong(f"{where}: expected {_describe(er)}, got {_describe(orow)}.")
    return CheckResult.ok()


# ─── Registry ────────────────────────────────────────────────────────────────

CHECKERS: Dict[str, Callable[..., CheckResult]] = {
    "exact": check_exact,
    "lines": check_lines,
    "tokens": check_tokens,
    "tokens_ci": check_tokens_ci,
    "float": check_float,
    "unordered_lines": check_unordered_lines,
    "unordered_tokens": check_unordered_tokens,
    "json_struct": check_json_struct,
    "sql_resultset": check_sql_resultset,
}

OPTIONS = {
    "float": {"abs_tol": float, "rel_tol": float},
    "json_struct": {"float_abs": float, "float_rel": float, "unordered": bool},
    "sql_resultset": {"ordered": bool, "check_names": bool, "float_abs": float, "float_rel": float},
}


def run_builtin(name: str, expected: bytes, output: bytes, options: Optional[Dict[str, Any]] = None) -> CheckResult:
    if name not in CHECKERS:
        raise ValueError(f"Unknown checker {name!r}")
    allowed = OPTIONS.get(name, {})
    opts = {}
    for key, value in (options or {}).items():
        if key not in allowed:
            raise ValueError(f"The {name} checker has no option {key!r}")
        opts[key] = allowed[key](value)
    return CHECKERS[name](expected, output, **opts)


# ─── Custom checkers (testlib exit codes) ────────────────────────────────────

TESTLIB_OK, TESTLIB_WA, TESTLIB_PE, TESTLIB_FAIL, TESTLIB_DIRT, TESTLIB_POINTS, TESTLIB_PARTIAL = 0, 1, 2, 3, 4, 7, 16


def read_custom_result(exit_code: int, message: bytes) -> CheckResult:
    """Turns a testlib-compatible checker's exit code and message into a result.

    0 accepted · 1 wrong answer · 2 presentation error (judged as wrong) · 3 the checker itself
    failed (an internal error, raised) · 7 partial credit: the message starts with the score
    as a fraction of the test (0..1), e.g. "0.5 found half of the pairs".
    """
    text = normalize(message).decode("utf-8", errors="replace").strip()
    if len(text) > 500:
        text = text[:500] + "…"
    if exit_code == TESTLIB_OK:
        return CheckResult(True, 1.0, text)
    if exit_code in (TESTLIB_WA, TESTLIB_PE, TESTLIB_DIRT):
        return CheckResult(False, 0.0, text or "Wrong answer.")
    if exit_code == TESTLIB_POINTS:
        head, _, rest = text.partition(" ")
        try:
            score = float(head)
        except ValueError as exc:
            raise ValueError(f"The checker gave partial credit without a score: {text!r}") from exc
        if not 0.0 <= score <= 1.0 or math.isnan(score):
            raise ValueError(f"The checker gave a score outside 0..1: {score}")
        return CheckResult(score >= 1.0, score, rest.strip())
    raise ValueError(f"The checker failed (exit code {exit_code}): {text}")
