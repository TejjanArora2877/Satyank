"""
Deterministic equivalence checks for numerical and algebraic answers.

A student's answer can be right in many written forms: y = ax + b for the reference
y = mx + c, 250 cm for 2.5 m, (x+1)^2 for x^2 + 2x + 1, 0.333 for 1/3. This module finds
the mathematical items in a piece of text (equations, expressions, numbers with units),
parses them with sympy, and decides whether a student item is equivalent to a reference
item. It never calls a language model and it never awards marks itself: the engine turns
a MathCheck into proposition credit.

Symbols are split into variables (fixed by the question, e.g. x and y) and free
parameters (constants such as m and c whose names are a convention). The split is
grounded in the question, the rubric and the passages retrieved from the reference
material: "where m is the gradient and c is the y-intercept" marks m and c as parameters.
Two forms with parameters are equivalent when each family of curves contains the other.

Student text is untrusted and sympy's parser evaluates Python, so every string is checked
against a whitelist before it is parsed, and the parser sees no Python builtins.
"""
from __future__ import annotations

import bisect
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
import itertools
import math
from math import comb
import random
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import sympy
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

EQUIVALENT = "equivalent"
UNIT_ISSUE = "equivalent_value_unit_issue"
NOT_EQUIVALENT = "not_equivalent"
UNPARSABLE = "unparsable"

# Credit the engine gives each status (unparsable: no credit decision, NLI decides)
STATUS_MULTIPLIER = {EQUIVALENT: 1.0, UNIT_ISSUE: 0.5, NOT_EQUIVALENT: 0.0}

_STATUS_RANK = {EQUIVALENT: 3, UNIT_ISSUE: 2, NOT_EQUIVALENT: 1, UNPARSABLE: 0}


@dataclass
class MathCheck:
    status: str
    method: str = ""
    reference_text: str = ""
    student_text: str = ""
    mapping: Dict[str, str] = field(default_factory=dict)
    note: str = ""
    # Other answers the student gave to the same unknown in other sentences
    conflicting: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, object]:
        return {
            "status": self.status,
            "method": self.method,
            "reference_text": self.reference_text,
            "student_text": self.student_text,
            "mapping": dict(self.mapping),
            "note": self.note,
            "conflicting_answers": list(self.conflicting),
        }


@dataclass
class Quantity:
    """A number in SI units, with the unit and the literal it was written as."""
    value: float                   # in SI base units
    unit_text: str = ""            # as written, "" when unitless
    unit_factor: float = 1.0       # SI value of one written unit
    dims: Tuple[int, ...] = (0,) * 7
    literal: str = ""              # the number as written ("2.50", "1/3")
    exact: bool = False            # the reference value is exact (fraction, pi), not rounded

    @property
    def has_unit(self) -> bool:
        return bool(self.unit_text)

    @property
    def value_in_written_unit(self) -> float:
        return self.value / self.unit_factor


@dataclass
class MathItem:
    kind: str                      # "equation" | "expression" | "number"
    text: str                      # the span as it appeared (after notation clean-up)
    lhs: Optional[sympy.Expr] = None
    rhs: Optional[sympy.Expr] = None
    expr: Optional[sympy.Expr] = None
    quantity: Optional[Quantity] = None
    label: Optional[str] = None    # "y" for y = ..., "f" for f(x) = ...
    label_is_call: bool = False    # the label was written f(x)
    pos: int = 0                   # where it starts in the text, for reading order
    sentence: int = 0              # which sentence of the text it is in
    list_group: Optional[int] = None  # numbers listed together: "3.2, 3.5 or 3.8"
    example: bool = False          # given as an example: "For example y = 2x + 1"

    def free_symbol_names(self) -> Set[str]:
        parts = [p for p in (self.lhs, self.rhs, self.expr) if p is not None]
        return {s.name for p in parts for s in p.free_symbols}


@dataclass
class MathContext:
    variables: Set[str] = field(default_factory=set)
    parameters: Set[str] = field(default_factory=set)
    sig_figs: Optional[int] = None
    decimal_places: Optional[int] = None
    rel_tolerance: float = 1e-3


# ---------------------------------------------------------------------------
# Notation clean-up
# ---------------------------------------------------------------------------

_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_UNICODE_OPS = {
    "×": "*", "·": "*", "⋅": "*", "∙": "*", "÷": "/", "−": "-", "–": "-", "—": "-",
    "π": " pi ", "√": " sqrt", "≈": "=", "＝": "=",
}


def _braced(text: str, i: int) -> Tuple[Optional[str], int]:
    """The contents of the {...} group starting at text[i] (spaces skipped), and the index after it."""
    while i < len(text) and text[i] == " ":
        i += 1
    if i >= len(text) or text[i] != "{":
        return None, i
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:j], j + 1
    return None, i


_LATEX_CMD = re.compile(r"\\(?:d|t)?frac|\\sqrt")
_ROOT_INDEX = re.compile(r"\s*\[([^\]]+)\]")


def _rewrite_latex_commands(t: str) -> str:
    """\\frac{a}{b} -> ((a)/(b)) and \\sqrt[n]{a} -> sqrt(a) or (a)^(1/n), braces nested any depth."""
    out: List[str] = []
    i = 0
    while i < len(t):
        m = _LATEX_CMD.match(t, i)
        if not m:
            out.append(t[i])
            i += 1
            continue
        j = m.end()
        if m.group(0).endswith("frac"):
            num, j = _braced(t, j)
            den, j2 = _braced(t, j) if num is not None else (None, j)
            if num is None or den is None:
                out.append(t[i])
                i += 1
                continue
            out.append(f"(({_rewrite_latex_commands(num)})/({_rewrite_latex_commands(den)}))")
            i = j2
            continue
        index = None
        im = _ROOT_INDEX.match(t, j)
        if im:
            index, j = im.group(1), im.end()
        body, j2 = _braced(t, j)
        if body is None:
            out.append(t[i])
            i += 1
            continue
        inner = _rewrite_latex_commands(body)
        out.append(f"sqrt({inner})" if index is None else f"(({inner})^(1/({index})))")
        i = j2
    return "".join(out)


def _strip_latex(text: str) -> str:
    """Rewrites the common LaTeX constructs into plain notation sympy can parse."""
    t = text
    t = re.sub(r"\\[()\[\]]", " ", t)          # \( \) \[ \]
    t = t.replace("$", " ")
    t = re.sub(r"\\(?:left|right|displaystyle|,|;|!|quad|qquad)", " ", t)
    t = re.sub(r"\\(?:mathrm|text|mathit|operatorname)\s*\{([^{}]*)\}", r" \1 ", t)
    t = _rewrite_latex_commands(t)
    t = re.sub(r"\\(?:cdot|times|ast)", "*", t)
    t = t.replace(r"\div", "/")
    t = re.sub(r"\\(sin|cos|tan|ln|log|exp|pi|theta|alpha|beta|lambda|mu|omega)\b", r" \1 ", t)
    t = re.sub(r"\^\s*\{([^{}]*)\}", r"^(\1)", t)
    t = re.sub(r"_\s*\{([^{}]*)\}", r"_\1", t)
    t = t.replace("{", "(").replace("}", ")")
    return t


_THOUSANDS = re.compile(r"\b\d{1,3}(?:,\d{3})+\b(?!\.\d)")


def _join_thousands(m: "re.Match[str]") -> str:
    """1,000,000 -> 1000000, but a coordinate pair (2,100) or a list 1,200, 3 is left alone."""
    before = m.string[:m.start()].rstrip()
    after = m.string[m.end():].lstrip()
    if (before and before[-1] in "([{,") or after.startswith(","):
        return m.group(0)
    return m.group(0).replace(",", "")


def normalize_notation(text: str) -> str:
    if not text:
        return ""
    t = _strip_latex(text)
    t = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+", lambda m: "^" + m.group(0).translate(_SUPERSCRIPTS), t)
    for k, v in _UNICODE_OPS.items():
        t = t.replace(k, v)
    # sin^2 x and sin^2(x) mean (sin x)^2
    t = re.sub(
        r"\b(sin|cos|tan|sec|csc|cot|sinh|cosh|tanh)\s*\^\s*\(?(\d)\)?\s*(\([^()]*\)|[A-Za-z0-9]+)",
        lambda m: f"{m.group(1)}({m.group(3).strip('()')})^{m.group(2)}", t,
    )
    # Scientific notation written out: 3.2 x 10^5, 3.2*10^-5 -> 3.2e5, 3.2e-5
    t = re.sub(
        r"(\d(?:\.\d+)?)\s*(?:\*|x|X)\s*10\s*\^\s*\(?\s*([+-]?\d+)\s*\)?",
        r"\1e\2", t,
    )
    # Thousands separators: 1,000,000 -> 1000000 (only full groups of three)
    t = _THOUSANDS.sub(_join_thousands, t)
    return t


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

# Dimensions: (m, kg, s, A, K, mol, cd)
_L, _M, _T, _I, _K, _N = (
    (1, 0, 0, 0, 0, 0, 0), (0, 1, 0, 0, 0, 0, 0), (0, 0, 1, 0, 0, 0, 0),
    (0, 0, 0, 1, 0, 0, 0), (0, 0, 0, 0, 1, 0, 0), (0, 0, 0, 0, 0, 1, 0),
)
_NONE = (0,) * 7


def _dim(*pairs: Tuple[Tuple[int, ...], int]) -> Tuple[int, ...]:
    out = [0] * 7
    for base, power in pairs:
        for i, b in enumerate(base):
            out[i] += b * power
    return tuple(out)


_FORCE = _dim((_M, 1), (_L, 1), (_T, -2))
_ENERGY = _dim((_FORCE, 1), (_L, 1))
_POWER = _dim((_ENERGY, 1), (_T, -1))

# unit -> (SI factor, dimensions). Deliberately left out: "in" (preposition),
# "t" (a time variable) and "ms" alongside m s (ambiguous); see _UNIT_ATOM.
UNITS: Dict[str, Tuple[float, Tuple[int, ...]]] = {
    "m": (1.0, _L), "km": (1e3, _L), "cm": (1e-2, _L), "mm": (1e-3, _L),
    "um": (1e-6, _L), "µm": (1e-6, _L), "μm": (1e-6, _L), "nm": (1e-9, _L),
    "ft": (0.3048, _L), "mi": (1609.344, _L),
    "kg": (1.0, _M), "g": (1e-3, _M), "mg": (1e-6, _M),
    "s": (1.0, _T), "sec": (1.0, _T), "min": (60.0, _T), "h": (3600.0, _T), "hr": (3600.0, _T),
    "A": (1.0, _I), "mA": (1e-3, _I), "K": (1.0, _K), "mol": (1.0, _N),
    "N": (1.0, _FORCE), "kN": (1e3, _FORCE),
    "J": (1.0, _ENERGY), "kJ": (1e3, _ENERGY), "MJ": (1e6, _ENERGY),
    "W": (1.0, _POWER), "kW": (1e3, _POWER), "MW": (1e6, _POWER),
    "Pa": (1.0, _dim((_FORCE, 1), (_L, -2))), "kPa": (1e3, _dim((_FORCE, 1), (_L, -2))),
    "Hz": (1.0, _dim((_T, -1))), "kHz": (1e3, _dim((_T, -1))),
    "V": (1.0, _dim((_POWER, 1), (_I, -1))),
    "C": (1.0, _dim((_I, 1), (_T, 1))),
    "ohm": (1.0, _dim((_POWER, 1), (_I, -2))), "Ω": (1.0, _dim((_POWER, 1), (_I, -2))),
    "L": (1e-3, _dim((_L, 3))), "mL": (1e-6, _dim((_L, 3))),
    "rad": (1.0, _NONE), "deg": (math.pi / 180, _NONE), "°": (math.pi / 180, _NONE),
    "%": (0.01, _NONE),
}

_UNIT_ATOM = r"(?:°|%|Ω|[a-zA-Zµμ]{1,3})(?:\s*\^\s*\(?-?\d\)?|-?\d(?![\d.]))?"
_UNIT_EXPR = re.compile(
    rf"\s*({_UNIT_ATOM}(?:\s*(?:/|\*|\s)\s*{_UNIT_ATOM})*)(?![A-Za-z0-9])"
)


def parse_unit(unit_text: str) -> Optional[Tuple[float, Tuple[int, ...]]]:
    """'m/s^2' -> (1.0, dims of acceleration). None when any part is not a known unit."""
    text = unit_text.strip()
    if not text:
        return None
    factor = 1.0
    dims = [0] * 7
    sign = 1
    for tok in re.findall(r"/|°|%|Ω|[a-zA-Zµμ]+(?:\s*\^\s*\(?-?\d\)?|-?\d)?", text):
        if tok == "/":
            sign = -1
            continue
        m = re.match(r"(°|%|Ω|[a-zA-Zµμ]+)\s*(?:\^\s*\(?(-?\d)\)?|(-?\d))?$", tok)
        if not m:
            return None
        name = m.group(1)
        power = int(m.group(2) or m.group(3) or 1) * sign
        if name not in UNITS:
            return None
        f, d = UNITS[name]
        factor *= f ** power
        for i in range(7):
            dims[i] += d[i] * power
    return factor, tuple(dims)


# ---------------------------------------------------------------------------
# Safe parsing
# ---------------------------------------------------------------------------

MAX_EXPR_CHARS = 200
MAX_OPS = 60

_FUNCS = {
    "sin": sympy.sin, "cos": sympy.cos, "tan": sympy.tan,
    "asin": sympy.asin, "acos": sympy.acos, "atan": sympy.atan,
    "arcsin": sympy.asin, "arccos": sympy.acos, "arctan": sympy.atan,
    "sinh": sympy.sinh, "cosh": sympy.cosh, "tanh": sympy.tanh,
    "log": sympy.log, "ln": sympy.log, "exp": sympy.exp, "sqrt": sympy.sqrt,
    "abs": sympy.Abs,
}
_CONSTANTS = {"pi": sympy.pi, "e": sympy.E}
_GREEK = {
    "alpha", "beta", "gamma", "delta", "epsilon", "theta", "lambda", "mu", "nu",
    "rho", "sigma", "tau", "phi", "omega",
}

# What sympy's generated code may reference. No Python builtins.
_SAFE_GLOBALS = {
    "__builtins__": {},
    "Symbol": sympy.Symbol, "Integer": sympy.Integer, "Float": sympy.Float,
    "Rational": sympy.Rational, "Function": sympy.Function,
    **_FUNCS, **_CONSTANTS,
}

_SAFE_INPUT = re.compile(r"^[A-Za-z0-9_\s+\-*/^().,]*$")
_TRANSFORMS = standard_transformations + (implicit_multiplication_application, convert_xor)


def _symbol_table(text: str) -> Dict[str, object]:
    """
    Pre-declares every identifier so the parser never looks a name up in Python:
    known function names map to sympy functions, Greek names stay whole, and other
    multi-letter names are left for implicit multiplication to split (ax -> a*x).
    """
    table: Dict[str, object] = {}
    for name in set(re.findall(r"[A-Za-z]+\d*", text)):
        if name in _FUNCS:
            table[name] = _FUNCS[name]
        elif name in _CONSTANTS:
            table[name] = _CONSTANTS[name]
        elif name in _GREEK or (len(name) == 1) or re.fullmatch(r"[A-Za-z]\d+", name):
            table[name] = sympy.Symbol(name)
    return table


MAX_EXPONENT = 30
# Most terms an expression may expand to: (a+b+c+d+e+f+g+h+k)^30 would be ~10^8
MAX_EXPANSION_TERMS = 400


def expansion_terms(expr: sympy.Expr, cap: int = 10**9) -> int:
    """
    An upper bound on the number of terms expand() would produce, worked out without
    expanding: sums add, products multiply, and a sum of n terms to the power e has
    C(n + e - 1, e) terms. Negative powers count too, since expand() expands them.
    """
    if expr.is_Atom:
        return 1
    if isinstance(expr, sympy.Add):
        return min(cap, sum(expansion_terms(a, cap) for a in expr.args))
    if isinstance(expr, sympy.Mul):
        total = 1
        for a in expr.args:
            total = min(cap, total * expansion_terms(a, cap))
        return total
    if isinstance(expr, sympy.Pow):
        base = expansion_terms(expr.base, cap)
        e = expr.exp
        if e.is_Integer and base > 1:
            n = abs(int(e))
            return min(cap, comb(base + n - 1, n)) if n <= 1000 else cap
        return base
    return min(cap, sum(expansion_terms(a, cap) for a in expr.args) or 1)


def _exponents_are_small(s: str) -> bool:
    """
    Refuses 10^10^10, 2^(3^4) and x^1000000 before sympy tries to evaluate or expand them.
    Every exponent must be a short literal no larger than MAX_EXPONENT, or a symbol.
    """
    t = s.replace("**", "^")
    if re.search(r"\d{40,}", t):
        return False
    for m in re.finditer(r"\^\s*", t):
        rest = t[m.end():]
        mm = re.match(r"\(([^()]*)\)|([+-]?\s*\d+(?:\.\d+)?)|([A-Za-z]\w*)", rest)
        if not mm:
            return False
        exponent = mm.group(0)
        if "^" in exponent:
            return False
        after = rest[mm.end():].lstrip()
        if after.startswith("^"):
            return False
        for num in re.findall(r"\d+(?:\.\d+)?", exponent):
            if float(num) > MAX_EXPONENT:
                return False
    return True


# Most decimal digits a constant may reach while parsing: 6.02*10^23 is 24, 9^900 is 859
MAX_DIGITS = 400


def _log10_bound(expr: sympy.Basic) -> float:
    """
    An upper bound on log10 of the size of an unevaluated expression's value, worked out
    without evaluating it. A symbol counts as up to 3, the range values are sampled in.
    Sizes of small fractions count as their reciprocals: 9^-(10^6) is as costly as 9^(10^6).
    """
    if expr.is_Number:
        v = abs(float(expr))
        return abs(math.log10(v)) if v and math.isfinite(v) else (0.0 if v == 0 else math.inf)
    if expr.is_Atom:
        return math.log10(3.2)
    args = [_log10_bound(a) for a in expr.args]
    if isinstance(expr, sympy.Add):
        return max(args) + math.log10(len(args))
    if isinstance(expr, sympy.Mul):
        return sum(args)
    if isinstance(expr, sympy.Pow):
        base, exp = args
        return base * 10 ** min(exp, 50.0)
    return max(args, default=0.0)


def _magnitudes_are_small(s: str) -> bool:
    """
    Refuses input whose numbers would be enormous once evaluated: 9^(30*30*30*30*30)
    or ((9^30)^30)^30 pass the literal check in _exponents_are_small but would make
    sympy compute an integer of millions of digits. Parsed first without evaluating,
    every constant exponent must be at most MAX_EXPONENT and every constant at most
    MAX_DIGITS digits.
    """
    try:
        tree = parse_expr(
            s,
            local_dict=_symbol_table(s),
            global_dict={**_SAFE_GLOBALS, "Add": sympy.Add, "Mul": sympy.Mul, "Pow": sympy.Pow},
            transformations=_TRANSFORMS,
            evaluate=False,
        )
    except Exception:  # noqa: BLE001 - what cannot be sized is not evaluated
        return False
    if not isinstance(tree, sympy.Basic):
        return False
    for node in sympy.preorder_traversal(tree):
        if not isinstance(node, sympy.Basic):
            continue
        if isinstance(node, sympy.Pow) and not node.exp.free_symbols:
            if 10 ** min(_log10_bound(node.exp), 50.0) > MAX_EXPONENT * (1 + 1e-9):
                return False
        if not node.free_symbols and _log10_bound(node) > MAX_DIGITS:
            return False
    return True


def safe_parse(text: str) -> Optional[sympy.Expr]:
    """Parses one expression, or returns None when it is not safe or not math."""
    if not text:
        return None
    s = text.strip()
    if not s or len(s) > MAX_EXPR_CHARS or not _SAFE_INPUT.match(s):
        return None
    if "__" in s or re.search(r"[A-Za-z_)\]]\s*\.\s*[A-Za-z_]", s):
        return None
    if s.count("(") != s.count(")"):
        return None
    # Subscripts written x_1 -> x1; any other underscore is not math
    s = re.sub(r"([A-Za-z])_(\d+)", r"\1\2", s)
    if "_" in s:
        return None
    if not _exponents_are_small(s) or not _magnitudes_are_small(s):
        return None
    try:
        expr = parse_expr(
            s,
            local_dict=_symbol_table(s),
            global_dict=dict(_SAFE_GLOBALS),
            transformations=_TRANSFORMS,
            evaluate=True,
        )
    except Exception:  # noqa: BLE001 - any parser failure means "not parsable"
        return None
    if not isinstance(expr, sympy.Expr):
        return None
    if sympy.count_ops(expr) > MAX_OPS or expansion_terms(expr) > MAX_EXPANSION_TERMS:
        return None
    return expr


# ---------------------------------------------------------------------------
# Extraction from text
# ---------------------------------------------------------------------------

# Short English words that must end a run of math tokens ("y = ax + b where a is...")
_STOPWORDS = {
    "a", "i", "an", "as", "at", "be", "by", "do", "if", "in", "is", "it", "of", "on",
    "or", "so", "to", "up", "we", "and", "are", "but", "can", "for", "has", "its",
    "not", "the", "was", "you", "all", "any", "how", "may", "now", "our", "out",
    "too", "use", "who", "why", "get", "got", "let", "per", "set", "see", "two",
    "one", "ten", "six", "new", "old",
}
_BIG_O = re.compile(r"(?i)\b(?:O|Omega|Theta|[A-Z]*SPACE|[A-Z]*TIME)\s*\(")

_TOKEN = re.compile(
    r"""
    (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<word>[A-Za-z]+(?:_?\d+)?)
  | (?P<op>[+\-*/^=])
  | (?P<lpar>\()
  | (?P<rpar>\))
  | (?P<ws>\s+)
  | (?P<other>.)
    """,
    re.VERBOSE,
)


def _is_math_word(word: str, prev: str, next_kind: Optional[str]) -> bool:
    """
    prev: "operator" (an operand is expected), "operand", or "" (start of a run).
    next_kind: the kind of the next non-space token, None at the end of the text.
    """
    lw = word.lower()
    if lw in _FUNCS or lw in _CONSTANTS or lw in _GREEK:
        return True
    if re.fullmatch(r"[A-Za-z]_?\d+", word):
        return True
    # Short letter clusters are products of symbols: mx, at, IV (P = IV), nRT (PV = nRT)
    if len(word) <= 3 and word.isalpha():
        if lw not in _STOPWORDS:
            return True
        if prev == "operator":
            return True   # "u + at", "y = a x": an operand is expected, so it is a symbol
        if len(word) == 1 and next_kind == "op":
            return True   # "A = 2m", "I = V/R": a letter straight before an operator
        if prev == "operand" and len(word) == 1:
            # "F = m a" but not "c is a line": the run must end or continue with an operator
            return next_kind in (None, "op", "rpar", "other")
        return False
    return False


def _math_runs(text: str) -> List[str]:
    """Maximal spans of math-looking tokens; prose words and punctuation end a span."""
    runs: List[str] = []
    cur: List[str] = []
    prev = ""
    tokens = [(m.lastgroup, m.group(0)) for m in _TOKEN.finditer(text)]
    solid = [i for i, (k, _) in enumerate(tokens) if k != "ws"]
    next_kind = {a: tokens[b][0] for a, b in zip(solid, solid[1:])}

    def flush():
        nonlocal cur, prev
        span = "".join(cur).strip()
        if span:
            runs.append(span)
        cur = []
        prev = ""

    for i, (kind, tok) in enumerate(tokens):
        if kind == "ws":
            if cur:
                cur.append(tok)
            continue
        if kind == "num":
            cur.append(tok)
            prev = "operand"
        elif kind == "word":
            if _is_math_word(tok, prev, next_kind.get(i)):
                cur.append(tok)
                prev = "operand"
            else:
                flush()
        elif kind in ("op", "lpar", "rpar"):
            cur.append(tok)
            prev = "operand" if kind == "rpar" else "operator"
        else:
            flush()
    flush()
    return runs


def _trim_run(run: str) -> str:
    run = run.strip()
    # Drop dangling operators and unmatched brackets at either end
    while run and run[-1] in "+-*/^=(":
        run = run[:-1].rstrip()
    while run and run[0] in "+*/^=)":
        run = run[1:].lstrip()
    while run.count("(") > run.count(")") and run.startswith("("):
        run = run[1:].lstrip()
    while run.count(")") > run.count("(") and run.endswith(")"):
        run = run[:-1].rstrip()
    return run


def _number_literal_is_exact(literal: str) -> bool:
    return not re.fullmatch(r"\s*-?\d*\.\d+(?:[eE][+-]?\d+)?\s*", literal)


def _quantity_from_number(value_text: str, unit_text: str) -> Optional[Quantity]:
    expr = safe_parse(value_text)
    if expr is None or expr.free_symbols:
        return None
    try:
        value = float(sympy.N(expr))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    factor, dims = 1.0, _NONE
    if unit_text:
        parsed = parse_unit(unit_text)
        if parsed is None:
            return None
        factor, dims = parsed
    return Quantity(
        value=value * factor, unit_text=unit_text.strip(), unit_factor=factor, dims=dims,
        literal=value_text.strip(), exact=_number_literal_is_exact(value_text),
    )


# A number with a unit stands alone: "2m + 3" or "x - 3 s" is algebra, not 2 metres
_NUMBER_WITH_UNIT = re.compile(
    r"(?<![A-Za-z0-9.^])(?<![+*/^-]\s)(?<![+*/^])(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    rf"((?:°|%|Ω|[a-zA-Zµμ]{{1,3}})(?:\s*\^\s*\(?-?\d\)?|-?\d(?![\d.]))?"
    rf"(?:\s*(?:/|\*)\s*{_UNIT_ATOM}|\s+(?:{_UNIT_ATOM})(?=\s*(?:/|\*|$|[,;.)]|\s+[a-z])))*)"
    r"(?![A-Za-z0-9(])(?!\s*[+*^=-])"
)


def _split_label(lhs_text: str) -> Tuple[Optional[str], bool, str]:
    """'f(x)' -> ('f', True, 'f(x)'); 'y' -> ('y', False, 'y'); otherwise no label."""
    s = lhs_text.strip()
    m = re.fullmatch(r"([A-Za-z])\s*\(\s*[A-Za-z]\s*\)", s)
    if m:
        return m.group(1), True, s
    if re.fullmatch(r"[A-Za-z](?:_?\d+)?", s):
        return s.replace("_", ""), False, s
    return None, False, s


_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|\n")
_CLAUSE_SPLIT = re.compile(r"[;\n]|,\s+(?=[A-Za-z]{2,})|(?<=[a-z0-9)])\.\s")


def sentences(text: str) -> List[str]:
    """The text's sentences, numbered as MathItem.sentence numbers them."""
    if not text:
        return []
    norm = normalize_notation(text)
    out, start = [], 0
    for m in _SENTENCE_END.finditer(norm):
        out.append(norm[start:m.end()])
        start = m.end()
    out.append(norm[start:])
    return out


def extract_math(text: str, include_bare_numbers: bool = True) -> List[MathItem]:
    """
    Finds the equations, expressions and numbers in a piece of text, in reading order.
    Big-O and complexity-class expressions are left to the prose grader.
    """
    if not text:
        return []
    norm = normalize_notation(text)
    items: List[MathItem] = []

    # 1. Numbers with units ("2.5 m", "9.8 m/s^2", "30°"), optionally labelled "v = 9.8 m/s"
    unit_spans: List[Tuple[int, int]] = []
    for m in _NUMBER_WITH_UNIT.finditer(norm):
        unit_text = m.group(2).strip()
        if not unit_text or parse_unit(unit_text) is None:
            continue
        if re.fullmatch(r"[A-Za-z]", unit_text) and m.start(2) == m.end(1):
            continue  # "y = 5h", "A = 2m": a coefficient and a symbol; "5 h" and "9.8m/s" stay units
        q = _quantity_from_number(m.group(1), unit_text)
        if q is None:
            continue
        label = None
        before = norm[:m.start()]
        lm = re.search(r"(?<![A-Za-z0-9_])([A-Za-z](?:_?\d+)?)\s*=\s*$", before)
        start = m.start()
        if lm:
            label = lm.group(1).replace("_", "")
            start = lm.start()
        unit_spans.append((start, m.end()))
        items.append(MathItem(
            kind="number", text=norm[start:m.end()].strip(), quantity=q, label=label, pos=start,
        ))

    # Blank the unit spans out so the same text is not read again as algebra ("2.5 m" -> 2.5*m)
    masked = list(norm)
    for s, e in unit_spans:
        for i in range(s, e):
            masked[i] = " " if masked[i] != "\n" else "\n"
    masked_text = "".join(masked)

    # 2. Equations and expressions
    clause_start = 0
    for sep in itertools.chain(_CLAUSE_SPLIT.finditer(masked_text), [None]):
        clause_end = sep.start() if sep else len(masked_text)
        clause = masked_text[clause_start:clause_end]
        offset = clause_start
        clause_start = sep.end() if sep else clause_end
        if _BIG_O.search(clause):
            continue
        cursor = 0
        for raw in _math_runs(clause):
            run = _trim_run(raw)
            if not run:
                continue
            found = clause.find(run, cursor)
            pos = offset + (found if found >= 0 else cursor)
            cursor = found + len(run) if found >= 0 else cursor
            if run.count("=") == 1:
                lhs_text, rhs_text = run.split("=")
                lhs_text, rhs_text = _trim_run(lhs_text), _trim_run(rhs_text)
                label, is_call, lhs_clean = _split_label(lhs_text)
                lhs = sympy.Symbol(label) if label else safe_parse(lhs_text)
                rhs = safe_parse(rhs_text)
                if lhs is None or rhs is None:
                    continue
                if not rhs.free_symbols and not lhs.free_symbols:
                    continue  # "2 + 2 = 4" style arithmetic is not an answer
                if label and not rhs.free_symbols:
                    # "x = 3.5": a labelled number
                    q = _quantity_from_number(rhs_text, "")
                    if q is not None:
                        items.append(MathItem(kind="number", text=run, quantity=q, label=label, pos=pos))
                        continue
                items.append(MathItem(
                    kind="equation", text=run, lhs=lhs, rhs=rhs,
                    label=label, label_is_call=is_call, pos=pos,
                ))
                continue
            if "=" in run:
                continue  # chains like a = b = c are left to the prose grader
            has_op = re.search(r"[+\-*/^]|\w\s*\(|\d\s*[A-Za-z]|[A-Za-z]\s*\d", run.lstrip("-"))
            expr = safe_parse(run)
            if expr is None:
                continue
            if expr.free_symbols:
                if not has_op:
                    continue  # a lone symbol such as "x" is a mention, not an answer
                items.append(MathItem(kind="expression", text=run, expr=expr, pos=pos))
            elif include_bare_numbers or has_op:
                q = _quantity_from_number(run, "")
                if q is not None:
                    items.append(MathItem(kind="number", text=run, quantity=q, pos=pos))
    # Sentence boundaries: . ! ? before a space or the end, or a line break (not 2.5)
    ends = [m.start() for m in _SENTENCE_END.finditer(norm)]
    for it in items:
        it.sentence = bisect.bisect_left(ends, it.pos)
        start = ends[it.sentence - 1] + 1 if it.sentence else 0
        it.example = bool(_EXAMPLE_CUE.search(norm[start:it.pos]))
    items.sort(key=lambda it: it.pos)
    _group_lists(items, norm)
    return items


# "For example y = 2x + 1": an illustration, not an answer
_EXAMPLE_CUE = re.compile(r"(?i)\b(?:for\s+example|for\s+instance|e\.\s?g\.|such\s+as)")
# What may stand between two listed values: "3.2, 3.5, 3.8 or 4.1"
_LIST_GAP = re.compile(r"(?i)^\s*(?:(?:,|;|/|\bor\b|\band\b|\beither\b)\s*)+$")


def _is_bare_value(it: MathItem) -> bool:
    return it.kind == "number" and it.quantity is not None and not it.label


def _group_lists(items: List[MathItem], norm: str) -> None:
    """Numbers without labels joined only by commas, 'or' or 'and' form one list."""
    group = 0
    for prev, cur in zip(items, items[1:]):
        if not (_is_bare_value(prev) and _is_bare_value(cur)):
            continue
        if _LIST_GAP.match(norm[prev.pos + len(prev.text):cur.pos]):
            if prev.list_group is None:
                group += 1
                prev.list_group = group
            cur.list_group = prev.list_group


def has_substantive_math(text: str) -> bool:
    """
    True when text holds math worth grading symbolically: an equation, an expression with
    an operator, a decimal number or a number with a unit. A bare integer ("lists 3
    examples") is not enough.
    """
    for it in extract_math(text, include_bare_numbers=True):
        if it.kind in ("equation", "expression"):
            return True
        q = it.quantity
        if q is not None and (q.has_unit or "." in q.literal or "/" in q.literal or it.label):
            return True
    return False


# ---------------------------------------------------------------------------
# Grounding: symbol roles and precision from the question, rubric and retrieved passages
# ---------------------------------------------------------------------------

_PARAM_NOUNS = (
    r"gradient|slope|intercept|y-intercept|x-intercept|constant|constants|coefficient|"
    r"coefficients|parameter|parameters|amplitude|period|phase|rate|initial|real numbers?|"
    r"integers?|scalars?|fixed"
)
_DECL_ONE = re.compile(
    rf"(?i)\b([A-Za-z])\s+(?:is|are|=|denotes|represents|being)\s+(?:the\s+|a\s+|an\s+|some\s+)?"
    rf"(?:\w+\s+){{0,2}}(?:{_PARAM_NOUNS})\b"
)
_DECL_LIST = re.compile(
    rf"(?i)\b([A-Za-z](?:\s*(?:,|and|&)\s*[A-Za-z])+)\s+(?:are|being)\s+(?:the\s+|some\s+)?"
    rf"(?:\w+\s+){{0,2}}(?:{_PARAM_NOUNS})\b"
)
_DECL_PREFIX = re.compile(
    rf"(?i)\b(?:for|with|where|some)\s+(?:(?:real|arbitrary|any|fixed)\s+)?"
    rf"(?:{_PARAM_NOUNS})\s+([A-Za-z](?:\s*(?:,|and|&)\s*[A-Za-z])*)\b"
)
_VARIABLE_DECL = re.compile(
    r"(?i)\b(?:in\s+terms\s+of|as\s+a\s+function\s+of|with\s+respect\s+to|for|solve\s+for|find|"
    r"variables?)\s+([A-Za-z](?:\s*(?:,|and|&)\s*[A-Za-z])*)\b"
)
_SIG_FIGS = re.compile(
    r"(?i)\b(\d+)\s*(?:s\.\s*f\b\.?|sf\b|sig(?:nificant)?\.?\s+fig(?:ure)?s?\b|sig\s*figs?\b)"
)
_DEC_PLACES = re.compile(r"(?i)\b(\d+)\s*(?:d\.\s*p\b\.?|dp\b|decimal\s+places?\b)")

_CONVENTIONAL_VARIABLES = {"x", "y", "z", "t"}
# Letters that name the constants of a general form such as y = mx + c or y = ax^2 + bx + c
_CONVENTIONAL_CONSTANTS = {"a", "b", "c", "d", "h", "k", "m", "n", "p", "q", "r"}


def _letters(group: str) -> Set[str]:
    return set(re.findall(r"\b([A-Za-z])\b", group))


def declared_parameters(texts: Iterable[str]) -> Set[str]:
    out: Set[str] = set()
    for t in texts:
        if not t:
            continue
        for m in _DECL_ONE.finditer(t):
            out.add(m.group(1))
        for m in _DECL_LIST.finditer(t):
            out |= _letters(m.group(1))
        for m in _DECL_PREFIX.finditer(t):
            out |= _letters(m.group(1))
    # The capital pronoun/article caught by the patterns is not a symbol
    return out - {"A", "I"}


def declared_variables(texts: Iterable[str]) -> Set[str]:
    out: Set[str] = set()
    for t in texts:
        if not t:
            continue
        for m in _VARIABLE_DECL.finditer(t):
            out |= {s for s in _letters(m.group(1)) if s not in {"a", "A", "I"}}
    return out


def build_math_context(
    question: str = "",
    criterion_description: str = "",
    model_answer: str = "",
    citation_snippets: Sequence[str] = (),
    rel_tolerance: float = 1e-3,
) -> MathContext:
    """
    Reads the question, the rubric and the retrieved reference passages for which symbols
    are free parameters (named constants such as m and c) and which are variables, and
    for any rounding instruction.
    """
    sources = [question, criterion_description, model_answer, *citation_snippets]
    ctx = MathContext(rel_tolerance=rel_tolerance)
    ctx.parameters = declared_parameters(sources)
    ctx.variables = declared_variables([question, criterion_description]) - ctx.parameters
    for t in (question, criterion_description):
        if not t:
            continue
        m = _SIG_FIGS.search(t)
        if m and ctx.sig_figs is None:
            ctx.sig_figs = int(m.group(1))
        m = _DEC_PLACES.search(t)
        if m and ctx.decimal_places is None:
            ctx.decimal_places = int(m.group(1))
    return ctx


# ---------------------------------------------------------------------------
# Numeric comparison
# ---------------------------------------------------------------------------

MIN_STUDENT_SIG_FIGS = 3


def _sig_figs(literal: str) -> Optional[int]:
    s = literal.strip().lstrip("+-")
    if not re.fullmatch(r"\d*\.?\d+(?:[eE][+-]?\d+)?", s):
        return None
    mant = re.split(r"[eE]", s)[0]
    digits = mant.replace(".", "").lstrip("0")
    if "." not in mant:
        digits = digits.rstrip("0") or digits
    return max(1, len(digits)) if digits else 1


def _half_ulp(literal: str) -> Optional[float]:
    """Half a unit in the last written place: '3.14' -> 0.005, '2.50' -> 0.005."""
    s = literal.strip().lstrip("+-")
    m = re.fullmatch(r"(\d*)\.(\d+)(?:[eE]([+-]?\d+))?", s)
    if not m:
        return None
    exp = int(m.group(3) or 0)
    return 0.5 * 10 ** (exp - len(m.group(2)))


def _round_half_up(x: float, places: int) -> float:
    """
    Rounds as a student is taught: 0.125 -> 0.13 at 2 d.p. Python's round() rounds halves
    to even and works on the binary value, so it gives 0.12, and 2.68 for 2.675 becomes 2.67.
    """
    if not math.isfinite(x):
        return x
    try:
        return float(Decimal(repr(x)).quantize(
            Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP, context=Context(prec=400),
        ))
    except (InvalidOperation, ValueError):
        return round(x, places)


def _round_sf(x: float, n: int) -> float:
    if x == 0 or not math.isfinite(x):
        return x
    return _round_half_up(x, n - 1 - int(math.floor(math.log10(abs(x)))))


def _close(a: float, b: float, rel: float = 1e-9) -> bool:
    return abs(a - b) <= rel * max(1.0, abs(a), abs(b))


def _numbers_match(ref: Quantity, stu: Quantity, ctx: MathContext) -> Tuple[bool, str]:
    """Compares two values in the reference's written unit. Returns (match, method)."""
    r = ref.value_in_written_unit
    s = stu.value / ref.unit_factor
    if ctx.sig_figs:
        return _close(_round_sf(r, ctx.sig_figs), _round_sf(s, ctx.sig_figs)), f"{ctx.sig_figs} s.f."
    if ctx.decimal_places is not None:
        dp = ctx.decimal_places
        return _close(_round_half_up(r, dp), _round_half_up(s, dp)), f"{dp} d.p."
    tol = ctx.rel_tolerance * abs(r)
    # A reference written to 3+ figures (3.14, 2.50) may itself be rounded, so anything
    # that rounds to it counts. With fewer (3.5, 0.5) the value is taken as exact: half a
    # unit in the last place would accept 3.54 for 3.5 and 0.54 for 0.5.
    if not ref.exact and (_sig_figs(ref.literal) or 0) >= MIN_STUDENT_SIG_FIGS:
        hu = _half_ulp(ref.literal)
        if hu is not None:
            tol = max(tol, hu * 1.000001)
    if abs(r - s) <= max(tol, 1e-12):
        return True, "numeric"
    # The student rounded an exact or more precise reference to enough figures
    sf = _sig_figs(stu.literal)
    stu_written = stu.value_in_written_unit
    if sf and sf >= MIN_STUDENT_SIG_FIGS:
        scale = stu.unit_factor / ref.unit_factor
        if _close(_round_sf(r / scale, sf), stu_written, 1e-9):
            return True, f"rounded to {sf} s.f."
    return False, "numeric"


def _compare_quantities(ref: MathItem, stu: MathItem, ctx: MathContext) -> MathCheck:
    rq, sq = ref.quantity, stu.quantity
    assert rq is not None and sq is not None
    base = dict(reference_text=ref.text, student_text=stu.text)
    if rq.has_unit and sq.has_unit:
        if rq.dims != sq.dims:
            ok, _ = _numbers_match(
                Quantity(rq.value_in_written_unit, literal=rq.literal, exact=rq.exact),
                Quantity(sq.value_in_written_unit, literal=sq.literal, exact=sq.exact), ctx,
            )
            if ok:
                return MathCheck(UNIT_ISSUE, "numeric", note=f"unit {rq.unit_text} expected", **base)
            return MathCheck(NOT_EQUIVALENT, "numeric", note=f"expected {ref.text}", **base)
        ok, method = _numbers_match(rq, sq, ctx)
        if ok:
            note = "" if sq.unit_text == rq.unit_text else f"{sq.unit_text} converted to {rq.unit_text}"
            return MathCheck(EQUIVALENT, method, note=note, **base)
        return MathCheck(NOT_EQUIVALENT, method, note=f"expected {ref.text}", **base)
    if rq.has_unit and not sq.has_unit and rq.dims == _NONE:
        # 12.5% against 0.125: a dimensionless value may be written as the bare fraction
        ok, method = _numbers_match(rq, Quantity(sq.value, unit_factor=rq.unit_factor, literal=sq.literal), ctx)
        if ok:
            return MathCheck(EQUIVALENT, method, note=f"written without {rq.unit_text}", **base)
    if rq.has_unit and not sq.has_unit:
        ok, method = _numbers_match(rq, Quantity(sq.value * rq.unit_factor, unit_factor=rq.unit_factor,
                                                 literal=sq.literal), ctx)
        if ok:
            return MathCheck(UNIT_ISSUE, method, note=f"unit {rq.unit_text} missing", **base)
        return MathCheck(NOT_EQUIVALENT, method, note=f"expected {ref.text}", **base)
    # Reference unitless: compare the student's number as written
    ok, method = _numbers_match(rq, Quantity(sq.value_in_written_unit, literal=sq.literal), ctx)
    return MathCheck(EQUIVALENT if ok else NOT_EQUIVALENT, method,
                     note="" if ok else f"expected {ref.text}", **base)


# ---------------------------------------------------------------------------
# Symbolic comparison (numeric sampling: deterministic, cannot hang like simplify)
# ---------------------------------------------------------------------------

_N_POINTS = 12


def _sample_points(symbols: Sequence[sympy.Symbol], seed: int) -> List[Dict[sympy.Symbol, float]]:
    """
    Deterministic test points: half with every symbol positive, half with random signs,
    so sqrt(x^2) and abs(x) are told apart from x.
    """
    rng = random.Random(seed)
    points = []
    for i in range(_N_POINTS):
        mixed = i >= _N_POINTS // 2
        points.append({
            s: rng.uniform(0.35, 2.65) * (rng.choice((-1, 1)) if mixed else 1) for s in symbols
        })
    return points


def _is_real(v: complex) -> bool:
    return abs(v.imag) <= 1e-12 * max(1.0, abs(v))


def _evalf(expr: sympy.Expr, point: Dict[sympy.Symbol, float]) -> Optional[complex]:
    try:
        v = complex(expr.evalf(subs=point, n=30))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    if not (math.isfinite(v.real) and math.isfinite(v.imag)):
        return None
    return v


def _identically_equal(a: sympy.Expr, b: sympy.Expr) -> bool:
    diff = a - b
    if expansion_terms(diff) <= MAX_EXPANSION_TERMS:
        try:
            if sympy.expand(diff) == 0:
                return True
        except Exception:  # noqa: BLE001
            pass
    syms = sorted(diff.free_symbols, key=lambda s: s.name)
    if not syms:
        va, vb = _evalf(a, {}), _evalf(b, {})
        return va is not None and vb is not None and abs(va - vb) <= 1e-9 * max(1.0, abs(va), abs(vb))
    good = 0
    for p in _sample_points(syms, seed=17):
        va, vb = _evalf(a, p), _evalf(b, p)
        # Only where both are defined and real: 2log(x) and log(x^2) agree wherever both
        # are real, while sqrt(x^2) and x differ at real negative points
        if va is None or vb is None or not (_is_real(va) and _is_real(vb)):
            continue
        if abs(va - vb) > 1e-8 * max(1.0, abs(va), abs(vb)):
            return False
        good += 1
    return good >= 3


def _proportional(e1: sympy.Expr, e2: sympy.Expr, variables: Set[sympy.Symbol]) -> bool:
    """e1 = k * e2 for a k that does not depend on the variables and is not zero."""
    if e1 == 0 or e2 == 0:
        return False
    all_syms = sorted(e1.free_symbols | e2.free_symbols, key=lambda s: s.name)
    var_syms = [s for s in all_syms if s in variables] or all_syms
    par_syms = [s for s in all_syms if s not in var_syms]
    for pp in _sample_points(par_syms, seed=5)[:3] if par_syms else [{}]:
        ratios: List[complex] = []
        for vp in _sample_points(var_syms, seed=29):
            point = {**pp, **vp}
            v1, v2 = _evalf(e1, point), _evalf(e2, point)
            if v1 is None or v2 is None or abs(v2) < 1e-12 or not (_is_real(v1) and _is_real(v2)):
                continue
            ratios.append(v1 / v2)
        if len(ratios) < 3:
            return False
        k = ratios[0]
        if abs(k) < 1e-9:
            return False
        if any(abs(r - k) > 1e-7 * max(1.0, abs(k)) for r in ratios[1:]):
            return False
    return True


def _solve_linear(zero: sympy.Expr, sym: sympy.Symbol) -> Optional[sympy.Expr]:
    """The solution of zero = 0 for sym when the equation is linear in sym, else None."""
    if sym not in zero.free_symbols or expansion_terms(zero) > MAX_EXPANSION_TERMS:
        return None
    try:
        poly = sympy.Poly(sympy.numer(sympy.together(zero)), sym)
    except sympy.PolynomialError:
        return None
    if poly.degree() != 1:
        return None
    a1, a0 = poly.all_coeffs()
    return -a0 / a1


def _same_relation(e1: sympy.Expr, e2: sympy.Expr, variables: Set[sympy.Symbol]) -> bool:
    """
    Two equations (as e = 0) hold for the same values: one is a constant multiple of the
    other (2y = 2mx + 2c), or both solve for a shared symbol to the same expression
    (PV = nRT and P = nRT/V).
    """
    if _proportional(e1, e2, variables):
        return True
    for sym in sorted(e1.free_symbols & e2.free_symbols, key=lambda x: x.name):
        r1, r2 = _solve_linear(e1, sym), _solve_linear(e2, sym)
        if r1 is not None and r2 is not None and _identically_equal(r1, r2):
            return True
    return False


def _as_zero_form(item: MathItem) -> Optional[sympy.Expr]:
    if item.kind == "equation":
        return item.lhs - item.rhs
    return None


def _definition_rhs(item: MathItem, variables: Set[str]) -> Optional[Tuple[str, sympy.Expr]]:
    """
    'y = mx + c' -> ('y', mx + c). An equation that is not already solved is solved for
    its label first (y = (y + 2x)/2 -> y = 2x), then for the first variable it is linear in.
    """
    if item.kind != "equation":
        return None
    if item.label and sympy.Symbol(item.label) not in item.rhs.free_symbols:
        return item.label, item.rhs
    zero = item.lhs - item.rhs
    order = ([item.label] if item.label else []) + sorted(v for v in variables if v != item.label)
    for name in order:
        sym = sympy.Symbol(name)
        sol = _solve_linear(zero, sym)
        if sol is not None and sym not in sol.free_symbols:
            return name, sympy.cancel(sol)
    return None


MAX_FAMILY_DEGREE = 3


def _eliminate(equations: List[sympy.Expr], unknowns: List[sympy.Symbol]) -> Optional[Dict[sympy.Symbol, sympy.Expr]]:
    """
    Solves a small polynomial system by substitution, in bounded time. sympy.solve has no
    time limit: a 3-unknown cubic system can run for minutes. Each step solves an equation
    that is linear in one unknown (k - m = 0 gives k = m; -2ah - b = 0 then gives h);
    one quadratic in a single unknown is allowed, for the factored form a(x - p)(x - q).
    Returns None when the system does not reduce this way.
    """
    def clean(exprs: Iterable[sympy.Expr]) -> Optional[List[sympy.Expr]]:
        out = []
        for e in exprs:
            e = sympy.numer(sympy.together(e))
            if expansion_terms(e) > MAX_EXPANSION_TERMS:
                return None
            e = sympy.expand(e)
            if e != 0:
                out.append(e)
        return out

    eqs = clean(equations)
    remaining = sorted(unknowns, key=lambda u: u.name)
    sol: Dict[sympy.Symbol, sympy.Expr] = {}
    quadratic_used = False
    while remaining and eqs is not None:
        step = None
        for e in sorted(eqs, key=lambda e: (len(e.free_symbols & set(remaining)), sympy.count_ops(e))):
            for u in remaining:
                v = _solve_linear(e, u)
                if v is not None and u not in v.free_symbols:
                    step = (u, sympy.cancel(v))
                    break
            if step:
                break
        if step is None and not quadratic_used:
            for e in eqs:
                in_e = e.free_symbols & set(remaining)
                if len(in_e) != 1:
                    continue
                u = next(iter(in_e))
                try:
                    poly = sympy.Poly(e, u)
                except sympy.PolynomialError:
                    continue
                if poly.degree() == 2:
                    a, b, c = poly.all_coeffs()
                    step = (u, (-b + sympy.sqrt(b**2 - 4 * a * c)) / (2 * a))
                    quadratic_used = True
                    break
        if step is None:
            return None
        u, v = step
        sol = {k: val.subs(u, v) for k, val in sol.items()}
        sol[u] = v
        remaining.remove(u)
        eqs = clean(e.subs(u, v) for e in eqs)
    return sol if eqs is not None and not remaining else None


def _family_equivalent(
    ref_rhs: sympy.Expr, stu_rhs: sympy.Expr,
    ref_params: List[sympy.Symbol], stu_params: List[sympy.Symbol],
    var_syms: List[sympy.Symbol],
) -> Optional[Dict[str, str]]:
    """
    Both forms are polynomials (or rational functions) in the variables with free
    parameters. They describe the same family when the reference's parameters can be
    chosen to match any student parameters, and the student's to match any reference
    parameters. Returns a readable mapping from each student parameter to its value in
    the reference's (k -> m, h -> -c/m), as renamed parameters are shown, or None.
    """
    def solvable(target: sympy.Expr, other: sympy.Expr, unknowns: List[sympy.Symbol]):
        if not unknowns or len(unknowns) > 4:
            return None
        num = sympy.numer(sympy.together(target - other))
        if expansion_terms(num) > MAX_EXPANSION_TERMS:
            return None
        try:
            coeffs = sympy.Poly(sympy.expand(num), *var_syms).coeffs()
        except sympy.PolynomialError:
            return None
        if len(coeffs) > 12:
            return None
        # solve() has no time limit, and a system of high degree in the unknowns can run
        # for minutes (y = a^13 b^7 x + b^11 a^3 + a^2). Real families are of degree 3 at
        # most: the vertex form a(x - h)^2 + k against ax^2 + bx + c.
        try:
            if any(sympy.Poly(c, *unknowns).total_degree() > MAX_FAMILY_DEGREE for c in coeffs):
                return None
        except sympy.PolynomialError:
            return None
        sol = _eliminate(coeffs, unknowns)
        if sol is None:
            return None
        try:
            return sol if all(sympy.cancel(c.subs(sol)) == 0 for c in coeffs) else None
        except Exception:  # noqa: BLE001
            return None

    fwd = solvable(ref_rhs, stu_rhs, ref_params)
    if fwd is None:
        return None
    back = solvable(stu_rhs, ref_rhs, stu_params)
    if back is None:
        return None
    return {str(k): str(v) for k, v in back.items()}


def _rename(expr: sympy.Expr, mapping: Dict[sympy.Symbol, sympy.Symbol]) -> sympy.Expr:
    return expr.xreplace(mapping)


def _compare_symbolic(ref: MathItem, stu: MathItem, ctx: MathContext) -> MathCheck:
    base = dict(reference_text=ref.text, student_text=stu.text)
    ref_names = ref.free_symbol_names()
    stu_names = stu.free_symbol_names()

    variables = set(ctx.variables)
    for it in (ref, stu):
        if it.label:
            variables.add(it.label)
    # Renameable constants: those the question, rubric or reference passages declare
    # ("where m is the gradient"), or, with no declaration, the constants of a textbook
    # general form in x and y (y = mx + c). Physics symbols such as F = ma are never
    # renamed on a guess, so F = mv is not accepted for it.
    params = set(ctx.parameters) & ref_names
    undeclared = ref_names - variables - params
    variables |= undeclared & _CONVENTIONAL_VARIABLES
    rest = undeclared - _CONVENTIONAL_VARIABLES
    if rest and not _has_numeric_coefficients(ref) and ref_names & {"x", "y"} \
            and rest <= _CONVENTIONAL_CONSTANTS:
        params |= rest
    variables |= (ref_names | stu_names) - params - (stu_names - ref_names)
    variables -= params

    ref_params = sorted((sympy.Symbol(n) for n in params), key=lambda s: s.name)
    var_syms = {sympy.Symbol(n) for n in variables}
    # A symbol the reference already uses keeps its meaning (v = a + ut is not v = u + at);
    # only symbols the student introduced may stand in for the reference's parameters.
    new_stu = sorted(
        (sympy.Symbol(n) for n in stu_names - variables - ref_names), key=lambda s: s.name
    )
    open_ref = [p for p in ref_params if p.name not in stu_names]

    def equal(r: MathItem, s_l, s_r, s_e) -> bool:
        if r.kind == "equation" and s_l is not None:
            return _same_relation(r.lhs - r.rhs, s_l - s_r, var_syms)
        if r.kind == "expression" and s_e is not None:
            return _identically_equal(r.expr, s_e)
        return False

    stu_l, stu_r, stu_e = stu.lhs, stu.rhs, stu.expr
    # Bare expression answering "find y": compare with the right-hand side of y = ...
    if ref.kind == "equation" and stu.kind == "expression":
        d = _definition_rhs(ref, variables)
        if d is not None and _identically_equal(d[1], stu.expr):
            return MathCheck(EQUIVALENT, "symbolic", **base)
        return MathCheck(NOT_EQUIVALENT, "symbolic", note=f"expected {ref.text}", **base)
    if ref.kind == "expression" and stu.kind == "equation":
        d = _definition_rhs(stu, variables)
        if d is not None and _identically_equal(ref.expr, d[1]):
            return MathCheck(EQUIVALENT, "symbolic", **base)
        return MathCheck(NOT_EQUIVALENT, "symbolic", note=f"expected {ref.text}", **base)

    # f(x) = ... against y = ...: rename the label so both describe the same quantity
    stu_label = stu.label
    if ref.kind == "equation" and stu.kind == "equation" and ref.label and stu.label \
            and ref.label != stu.label and (ref.label_is_call or stu.label_is_call):
        sub = {sympy.Symbol(stu.label): sympy.Symbol(ref.label)}
        stu_l, stu_r = _rename(stu_l, sub), _rename(stu_r, sub)
        new_stu = [s for s in new_stu if s.name != stu.label]
        stu_label = ref.label

    # 1. Same symbols
    if equal(ref, stu_l, stu_r, stu_e):
        return MathCheck(EQUIVALENT, "symbolic", **base)

    # 2. New parameter names, one-to-one (y = ax + b for y = mx + c)
    if open_ref and new_stu and len(new_stu) == len(open_ref) and len(open_ref) <= 4:
        for perm in itertools.permutations(open_ref):
            sub = dict(zip(new_stu, perm))
            sl = _rename(stu_l, sub) if stu_l is not None else None
            sr = _rename(stu_r, sub) if stu_r is not None else None
            se = _rename(stu_e, sub) if stu_e is not None else None
            if equal(ref, sl, sr, se):
                mapping = {str(k): str(v) for k, v in sub.items()}
                return MathCheck(EQUIVALENT, "renamed parameters", mapping=mapping, **base)

    # 3. The same family under a reparametrisation (y = k(x - h) for y = mx + c)
    if open_ref and new_stu:
        fresh = {s: sympy.Symbol(f"{s.name}__s") for s in new_stu}
        ref_side = stu_side = None
        others = sorted(var_syms, key=lambda s: s.name)
        if ref.kind == "equation" and stu.kind == "equation":
            rd = _definition_rhs(ref, variables)
            sd = _definition_rhs(
                MathItem(kind="equation", text=stu.text, lhs=stu_l, rhs=stu_r, label=stu_label), variables
            )
            if rd and sd and rd[0] == sd[0]:
                ref_side, stu_side = rd[1], sd[1]
                others = [v for v in others if v.name != rd[0]]
        elif ref.kind == "expression" and stu.kind == "expression":
            ref_side, stu_side = ref.expr, stu_e
        if ref_side is not None and stu_side is not None:
            mapping = _family_equivalent(
                ref_side, _rename(stu_side, fresh), open_ref, list(fresh.values()), others
            )
            if mapping is not None:
                mapping = {k.replace("__s", ""): v.replace("__s", "") for k, v in mapping.items()}
                return MathCheck(EQUIVALENT, "same family of forms", mapping=mapping, **base)

    return MathCheck(NOT_EQUIVALENT, "symbolic", note=f"expected an expression equivalent to {ref.text}",
                     **base)


def _has_numeric_coefficients(item: MathItem) -> bool:
    parts = [p for p in (item.lhs, item.rhs, item.expr) if p is not None]
    for p in parts:
        for n in p.atoms(sympy.Number):
            if n not in (0, 1, -1) and not (isinstance(n, sympy.Integer) and _is_exponent_only(p, n)):
                return True
    return False


def _is_exponent_only(expr: sympy.Expr, n: sympy.Number) -> bool:
    """True when n only appears as a power (x^2 is still a general form)."""
    for sub in sympy.preorder_traversal(expr):
        if isinstance(sub, sympy.Pow) and sub.exp == n:
            continue
        if isinstance(sub, (sympy.Mul, sympy.Add)) and n in sub.args:
            return False
    return True


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def check_equivalence(reference: MathItem, student: MathItem, ctx: Optional[MathContext] = None) -> MathCheck:
    ctx = ctx or MathContext()
    base = dict(reference_text=reference.text, student_text=student.text)
    try:
        if reference.kind == "number" or student.kind == "number":
            if reference.kind == "number" and student.kind == "number":
                if reference.label and student.label and reference.label != student.label \
                        and reference.label not in ctx.parameters:
                    # "x = 3" answers a different unknown than "y = 3"
                    return MathCheck(NOT_EQUIVALENT, "numeric", note=f"expected {reference.text}", **base)
                return _compare_quantities(reference, student, ctx)
            # A number against an expression with no free symbols (1/3, sqrt(2), 2pi)
            other = student if reference.kind == "number" else reference
            e = other.expr if other.kind == "expression" else (
                other.rhs if other.kind == "equation" and other.label else None)
            num_item = reference if reference.kind == "number" else student
            if e is not None and e.free_symbols and num_item.quantity is not None \
                    and not num_item.quantity.has_unit:
                # sin(x)^2 + cos(x)^2 against 1
                n = sympy.nsimplify(num_item.quantity.value)
                ok = _identically_equal(e, n)
                return MathCheck(EQUIVALENT if ok else NOT_EQUIVALENT, "symbolic",
                                 note="" if ok else f"expected {reference.text}", **base)
            if e is not None and not e.free_symbols:
                q = Quantity(float(sympy.N(e)), literal=other.text, exact=True)
                as_num = MathItem(kind="number", text=other.text, quantity=q, label=other.label)
                if reference.kind == "number":
                    return _compare_quantities(reference, as_num, ctx)
                return _compare_quantities(as_num, student, ctx)
            return MathCheck(NOT_EQUIVALENT, "numeric", note=f"expected {reference.text}", **base)
        return _compare_symbolic(reference, student, ctx)
    except Exception as exc:  # noqa: BLE001 - a checker failure must never fail grading
        return MathCheck(UNPARSABLE, "error", note=type(exc).__name__, **base)


def _is_constant(item: MathItem) -> bool:
    if item.kind == "number":
        return True
    if item.kind == "expression":
        return not item.expr.free_symbols
    return bool(item.label) and not item.rhs.free_symbols


def _comparable(reference: MathItem, student: MathItem) -> bool:
    """
    A stray number in prose ("in 1990") is no answer to y = mx + c: a symbolic reference is
    compared with symbolic student items only, and a numeric one with numbers only. A
    number may still answer an identity (sin^2 x + cos^2 x = 1).
    """
    if _is_constant(reference):
        return _is_constant(student)
    if _is_constant(student):
        return reference.kind == "expression" and student.kind == "number" \
            and student.quantity is not None and not student.quantity.has_unit
    return True


def is_stray_number(item: MathItem) -> bool:
    """A bare whole number in prose ("in 1990", "3 steps"): no label, unit or decimal point."""
    q = item.quantity
    return item.kind == "number" and q is not None and not item.label and not q.has_unit \
        and bool(re.fullmatch(r"-?\d+", q.literal.strip()))


def substantive_items(items: Sequence[MathItem]) -> List[MathItem]:
    """Drops bare whole numbers (counts, years) when real math sits beside them."""
    kept = [it for it in items if not is_stray_number(it)]
    return kept or list(items)


def _labels_match(reference: MathItem, student: MathItem) -> bool:
    """y = ... answers y = ...; f(x) = ... may stand for y = ..."""
    if not reference.label or not student.label:
        return False
    if reference.label == student.label:
        return True
    return reference.kind == "equation" and student.kind == "equation" \
        and (reference.label_is_call or student.label_is_call)


def _answers_same_unknown(reference: MathItem, student: MathItem) -> bool:
    """
    Whether a student item is an attempt at what the reference asks for, so that a
    mismatch means a wrong answer rather than unrelated math. E = mc^2 is no attempt at
    y = mx + c; y = x^2 is.
    """
    if reference.label:
        if _labels_match(reference, student):
            return True
        # A bare expression answering "find y": 2x for y = (y + 2x)/2
        return reference.kind == "equation" and student.kind == "expression" \
            and bool(reference.free_symbol_names() & student.free_symbol_names())
    rq, sq = reference.quantity, student.quantity
    if rq is not None:
        if student.label:
            return False
        if rq.has_unit:
            return sq is not None and sq.has_unit and sq.dims == rq.dims
        return _is_constant(student)
    if reference.kind == "expression" and not student.label:
        ref_syms = reference.free_symbol_names()
        return bool(ref_syms & student.free_symbol_names()) or _is_constant(student)
    return False


def _competes(reference: MathItem, student: MathItem, matched: MathItem) -> bool:
    """
    A later answer to the same unknown in the same sentence as the match, so that
    'x = 2 or x = 3.5 or x = 7' reads as the final answer 7. An example in another
    sentence ('For example y = 2x + 1') or another quantity ('a 0.5 m offset') is not one.
    """
    if matched.list_group is not None and student.list_group == matched.list_group:
        # "3.2, 3.5, 3.8 or 4.1": a list of guesses, the last of the same kind counts
        return student.quantity.dims == matched.quantity.dims
    return bool(reference.label) and student.label == reference.label \
        and _is_constant(student) == _is_constant(reference) \
        and student.sentence == matched.sentence


def best_match(references: Sequence[MathItem], students: Sequence[MathItem], ctx: MathContext) -> MathCheck:
    """
    For one rubric statement: every reference item must be matched by some student item.
    Returns the weakest of the per-reference results (so 'x = 2 and x = 3' needs both).

    Rules, as a marker would read the answer:
    - When a sentence gives several answers to the same unknown, the last one counts:
      'x = 2 or x = 3.5 or x = 7' does not earn the marks for 3.5.
    - A mismatch is a wrong answer only when the student attempted this unknown. Math
      about something else (E = mc^2 beside a worded y = mx + c), or stray whole numbers
      in prose, is no verdict either way, and the statement goes back to NLI.
    """
    if not references:
        return MathCheck(UNPARSABLE, "no reference math")
    if not students:
        return MathCheck(UNPARSABLE, "no student math", reference_text="; ".join(r.text for r in references))
    per_ref: List[MathCheck] = []
    for r in references:
        candidates = [s for s in students if _comparable(r, s)]
        if not candidates:
            per_ref.append(MathCheck(UNPARSABLE, "no comparable student math", reference_text=r.text))
            continue
        results = [(s, check_equivalence(r, s, ctx)) for s in candidates]
        # The latest of the best matches anchors the same-sentence check below
        best_item, best = max(results, key=lambda sc: (_STATUS_RANK[sc[1].status], sc[0].pos))

        if best.status != NOT_EQUIVALENT:
            competing = [s for s in candidates if _competes(r, s, best_item)]
            if competing:
                last = max(competing, key=lambda it: it.pos)
                answers_some_reference = any(
                    _STATUS_RANK[check_equivalence(ref, last, ctx).status] >= _STATUS_RANK[UNIT_ISSUE]
                    for ref in references if _comparable(ref, last)
                )
                if not answers_some_reference:
                    best = MathCheck(
                        NOT_EQUIVALENT, best.method, reference_text=r.text, student_text=last.text,
                        note=f"the final answer given is {last.text}",
                    )
            if best.status != NOT_EQUIVALENT and r.label:
                # Different answers to the same unknown in other sentences ("x = 2.
                # x = 3.5. x = 7."): the credit stands, and a teacher is asked to look
                best.conflicting = list(dict.fromkeys(
                    s.text for s in candidates
                    if s.label == r.label and s.sentence != best_item.sentence and not s.example
                    and _is_constant(s) == _is_constant(r)
                    and not any(
                        _STATUS_RANK[check_equivalence(ref, s, ctx).status] >= _STATUS_RANK[UNIT_ISSUE]
                        for ref in references if _comparable(ref, s)
                    )
                ))
        elif not is_stray_number(r) and all(is_stray_number(s) for s in candidates):
            best = MathCheck(UNPARSABLE, "only stray numbers", reference_text=r.text)
        elif not any(_answers_same_unknown(r, s) for s in candidates):
            best = MathCheck(UNPARSABLE, "no attempt at this unknown", reference_text=r.text)
        per_ref.append(best)
    result = min(per_ref, key=lambda c: _STATUS_RANK[c.status])
    result.conflicting = list(dict.fromkeys(t for c in per_ref for t in c.conflicting))
    return result


_ROLE = re.compile(
    r"(?i)\b([A-Za-z])\s+(?:is|denotes|represents|stands\s+for)\s+(?:the\s+|a\s+|an\s+)?"
    r"((?:[A-Za-z][\w-]*\s+){0,2}[A-Za-z][\w-]*)"
)


def symbol_roles(texts: Iterable[str]) -> Dict[str, Set[str]]:
    """'m is the gradient and c is the y-intercept' -> {'m': {'gradient'}, 'c': {'y-intercept', 'intercept'}}."""
    roles: Dict[str, Set[str]] = {}
    for t in texts:
        for m in _ROLE.finditer(t or ""):
            sym = m.group(1)
            if sym == "I":
                continue  # the pronoun
            words = {w.lower() for w in m.group(2).split()}
            words |= {w.split("-")[-1] for w in words if "-" in w}
            roles.setdefault(sym, set()).update(w for w in words if len(w) > 2)
    return roles


def describe(check: MathCheck) -> str:
    """One line for feedback and concept lists."""
    if check.status == EQUIVALENT:
        line = f"Equivalent form: {check.student_text}"
        if check.mapping:
            line += " (" + ", ".join(f"{k}→{v}" for k, v in check.mapping.items()) + ")"
        elif check.note:
            line += f" ({check.note})"
        return line
    if check.status == UNIT_ISSUE:
        return f"Correct value {check.student_text}, but {check.note}"
    if check.status == NOT_EQUIVALENT:
        line = f"Expected an answer equivalent to {check.reference_text}"
        if check.note.startswith("the final answer given"):
            line += f"; {check.note}"
        return line
    return ""


def sympy_version() -> str:
    return sympy.__version__


__all__ = [
    "EQUIVALENT", "UNIT_ISSUE", "NOT_EQUIVALENT", "UNPARSABLE", "STATUS_MULTIPLIER",
    "MathCheck", "MathItem", "MathContext", "Quantity",
    "normalize_notation", "safe_parse", "extract_math", "has_substantive_math",
    "build_math_context", "declared_parameters", "declared_variables",
    "check_equivalence", "best_match", "describe", "parse_unit", "sympy_version",
    "substantive_items", "expansion_terms", "is_stray_number", "symbol_roles",
]
