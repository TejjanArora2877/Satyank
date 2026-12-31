"""
Function (LeetCode-style) problems: the student writes one function; a driver reads the
arguments, calls it and writes the result as JSON.

A signature names the function, its parameters and the return type:

    {"function": "twoSum", "params": [{"name": "nums", "type": "int[]"},
                                       {"name": "target", "type": "int"}],
     "returns": "int[]"}

`"returns": "void"` with `"output": "<parameter name>"` judges a parameter the function
changes in place. Types: int (32-bit), long (64-bit), double, bool, char (one ASCII
character), string, T[] and T[][] of those, ListNode (a linked list, written as an array)
and TreeNode (a binary tree in LeetCode's level order, nulls for missing children).

A test's input has one JSON value per parameter, one per line; its answer is the expected
result as JSON, compared by the json_struct checker (numbers within a tolerance). Python,
Java, C++, JavaScript and TypeScript are supported (C has no standard way to return an array).

Each language's driver keeps the student's line numbers in compiler and runtime errors:
Python and JavaScript load the student's file under its own name, Java compiles it as its
own file, C++ marks it with #line, and TypeScript puts the student's code first.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, List, Optional

from .judge import RESULT_FILE_PREFIX, Program
from .languages.registry import JAVA_PACKAGE, Language, SourceProblem, _strip_java_comments_and_strings

LANGUAGES = ("python", "java", "cpp", "javascript", "typescript", "csharp", "kotlin")
SCALARS = ("int", "long", "double", "bool", "char", "string")
NODES = ("ListNode", "TreeNode")
RESULT_FILE = RESULT_FILE_PREFIX + "result.json"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RESERVED = {
    # names that would clash with a keyword or the driver in one of the languages
    "and", "as", "assert", "async", "await", "break", "case", "catch", "char", "class", "const", "continue",
    "def", "default", "del", "delete", "do", "double", "elif", "else", "enum", "except", "export", "extends",
    "false", "final", "finally", "float", "for", "from", "function", "global", "goto", "if", "import", "in",
    "instanceof", "int", "interface", "is", "lambda", "let", "long", "new", "None", "nonlocal", "not", "null",
    "or", "package", "pass", "private", "protected", "public", "raise", "return", "short", "static", "super",
    "switch", "this", "throw", "throws", "true", "True", "False", "try", "typeof", "var", "void", "while",
    "with", "yield", "bool", "string", "vector", "std", "auto", "main", "Main", "Solution", "ListNode",
    "TreeNode", "args", "self", "D", "Satyank",
}
INT32 = (-(2 ** 31), 2 ** 31 - 1)
INT64 = (-(2 ** 63), 2 ** 63 - 1)
JS_SAFE = 2 ** 53 - 1
MAX_NODES = 1_000_000


class SignatureError(ValueError):
    """The signature is not valid (shown to the teacher)."""


@dataclass(frozen=True)
class Param:
    name: str
    type: str


@dataclass(frozen=True)
class Signature:
    function: str
    params: tuple
    returns: str
    output: Optional[str] = None      # void functions: the parameter that is judged

    def to_dict(self) -> dict:
        d = {"function": self.function, "params": [{"name": p.name, "type": p.type} for p in self.params],
             "returns": self.returns}
        if self.output:
            d["output"] = self.output
        return d

    @property
    def result_type(self) -> str:
        if self.returns != "void":
            return self.returns
        return next(p.type for p in self.params if p.name == self.output)

    def uses(self, base: str) -> bool:
        return any(_base(t) == base for t in [p.type for p in self.params] + [self.result_type])


def _base(t: str) -> str:
    return t.replace("[]", "")


def _depth(t: str) -> int:
    return t.count("[]")


def _valid_type(t: str) -> bool:
    if t in NODES:
        return True
    base, depth = _base(t), _depth(t)
    return base in SCALARS and depth <= 2 and t == base + "[]" * depth


def parse_signature(data: Any) -> Signature:
    if not isinstance(data, dict):
        raise SignatureError("The function signature is missing.")
    name = str(data.get("function") or "").strip()
    if not IDENT.match(name) or name in RESERVED:
        raise SignatureError(f"“{name}” can't be used as the function's name.")
    raw = data.get("params")
    if not isinstance(raw, list) or not raw:
        raise SignatureError("The function needs at least one parameter.")
    if len(raw) > 12:
        raise SignatureError("A function can have at most 12 parameters.")
    params, seen = [], set()
    for p in raw:
        pname = str((p or {}).get("name") or "").strip()
        ptype = str((p or {}).get("type") or "").strip()
        if not IDENT.match(pname) or pname in RESERVED or pname.startswith(("__", "satyank")):
            raise SignatureError(f"“{pname}” can't be used as a parameter name.")
        if pname in seen:
            raise SignatureError(f"Two parameters are called “{pname}”.")
        if not _valid_type(ptype):
            raise SignatureError(f"Parameter “{pname}” has an unknown type “{ptype}”.")
        seen.add(pname)
        params.append(Param(pname, ptype))
    returns = str(data.get("returns") or "").strip()
    output = data.get("output") or None
    if returns == "void":
        if output not in seen:
            raise SignatureError("A function that returns nothing must name the parameter it changes (output).")
        if next(p.type for p in params if p.name == output) in SCALARS:
            raise SignatureError("The parameter a void function changes must be an array, a list or a tree.")
    elif not _valid_type(returns):
        raise SignatureError(f"Unknown return type “{returns}”.")
    else:
        output = None
    return Signature(name, tuple(params), returns, output)


# ─── Checking test data against the signature ────────────────────────────────

def _check_value(value: Any, t: str, where: str, js: bool) -> Optional[str]:
    if t == "ListNode":
        t = "int[]"
    if t == "TreeNode":
        if not isinstance(value, list):
            return f"{where}: expected a tree in level order, such as [1,null,2]"
        if value and value[0] is None:
            return f"{where}: a tree's first value (the root) can't be null"
        for i, v in enumerate(value):
            if v is not None:
                problem = _check_value(v, "int", f"{where}[{i}]", js)
                if problem:
                    return problem
        return None
    if t.endswith("[]"):
        if not isinstance(value, list):
            return f"{where}: expected an array"
        for i, v in enumerate(value):
            problem = _check_value(v, t[:-2], f"{where}[{i}]", js)
            if problem:
                return problem
        return None
    if t in ("int", "long"):
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{where}: expected a whole number, got {json.dumps(value)[:40]}"
        lo, hi = INT32 if t == "int" else INT64
        if not lo <= value <= hi:
            return f"{where}: {value} doesn't fit in a {'32' if t == 'int' else '64'}-bit {t}"
        if js and abs(value) > JS_SAFE:
            return (f"{where}: {value} is larger than JavaScript numbers hold exactly (2^53); "
                    "remove JavaScript and TypeScript from the problem's languages or use smaller values")
        return None
    if t == "double":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return f"{where}: expected a number"
        return None
    if t == "bool":
        return None if isinstance(value, bool) else f"{where}: expected true or false"
    if t == "char":
        if not isinstance(value, str) or len(value) != 1 or ord(value) > 127:
            return f"{where}: expected one ASCII character as a string, such as \"a\""
        return None
    if t == "string":
        return None if isinstance(value, str) else f"{where}: expected a string"
    return f"{where}: unknown type {t}"


def _loads(text: str) -> Any:
    def no_constants(name):
        raise ValueError(f"{name} is not allowed")
    return json.loads(text, parse_constant=no_constants)


def check_input(text: str, sig: Signature, js: bool) -> List[str]:
    """Problems with a test's input: one JSON value per parameter, one per line."""
    lines = [line for line in text.replace("\r\n", "\n").split("\n") if line.strip()]
    if len(lines) != len(sig.params):
        return [f"Expected {len(sig.params)} line(s), one JSON value per parameter "
                f"({', '.join(p.name for p in sig.params)}); found {len(lines)}."]
    problems = []
    for line, p in zip(lines, sig.params):
        try:
            value = _loads(line)
        except ValueError as exc:
            problems.append(f"{p.name}: not valid JSON ({exc})")
            continue
        problem = _check_value(value, p.type, p.name, js)
        if problem:
            problems.append(problem)
    return problems


def canonical_answer(text: str, sig: Signature) -> str:
    """The expected answer re-written as compact JSON; raises ValueError if it doesn't fit the type."""
    try:
        value = _loads(text.strip())
    except ValueError as exc:
        raise ValueError(f"The answer is not valid JSON ({exc}).") from exc
    t = sig.result_type
    problem = _check_value(value, t, "the answer", js=False)
    if problem:
        raise ValueError(problem[0].upper() + problem[1:] + ".")
    if t == "TreeNode":
        while value and value[-1] is None:
            value = value[:-1]
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


# ─── Starter code ────────────────────────────────────────────────────────────

PY_TYPES = {"int": "int", "long": "int", "double": "float", "bool": "bool", "char": "str", "string": "str",
            "ListNode": "Optional[ListNode]", "TreeNode": "Optional[TreeNode]"}
JAVA_TYPES = {"int": "int", "long": "long", "double": "double", "bool": "boolean", "char": "char",
              "string": "String", "ListNode": "ListNode", "TreeNode": "TreeNode"}
CPP_TYPES = {"int": "int", "long": "long long", "double": "double", "bool": "bool", "char": "char",
             "string": "string", "ListNode": "ListNode*", "TreeNode": "TreeNode*"}
TS_TYPES = {"int": "number", "long": "number", "double": "number", "bool": "boolean", "char": "string",
            "string": "string", "ListNode": "ListNode | null", "TreeNode": "TreeNode | null"}


def _py_type(t: str) -> str:
    base, depth = _base(t), _depth(t)
    inner = PY_TYPES[base]
    for _ in range(depth):
        inner = f"List[{inner}]"
    return inner


def _java_type(t: str) -> str:
    return JAVA_TYPES[_base(t)] + "[]" * _depth(t)


def _cpp_type(t: str) -> str:
    inner = CPP_TYPES[_base(t)]
    for _ in range(_depth(t)):
        inner = f"vector<{inner}>"
    return inner


def _cpp_param(t: str) -> str:
    return _cpp_type(t) + ("&" if _depth(t) else "")


def _ts_type(t: str) -> str:
    return TS_TYPES[_base(t)] + "[]" * _depth(t) if _depth(t) else TS_TYPES[t]


PY_NODES = '''# Definition for a linked list node (given):
# class ListNode:
#     def __init__(self, val=0, next=None):
#         self.val = val
#         self.next = next
# Definition for a binary tree node (given):
# class TreeNode:
#     def __init__(self, val=0, left=None, right=None):
#         self.val = val
#         self.left = left
#         self.right = right
'''
JAVA_NODES = '''/*
 * Given:
 * class ListNode { int val; ListNode next; ListNode() {} ListNode(int val) { this.val = val; }
 *                  ListNode(int val, ListNode next) { this.val = val; this.next = next; } }
 * class TreeNode { int val; TreeNode left, right; TreeNode() {} TreeNode(int val) { this.val = val; }
 *                  TreeNode(int val, TreeNode left, TreeNode right) { ... } }
 */
'''
CPP_NODES = '''/*
 * Given:
 * struct ListNode { int val; ListNode *next; ListNode(int x = 0, ListNode *next = nullptr); };
 * struct TreeNode { int val; TreeNode *left, *right;
 *                   TreeNode(int x = 0, TreeNode *left = nullptr, TreeNode *right = nullptr); };
 */
'''
JS_NODES = '''/*
 * Given:
 * function ListNode(val, next) { this.val = val ?? 0; this.next = next ?? null; }
 * function TreeNode(val, left, right) { this.val = val ?? 0; this.left = left ?? null; this.right = right ?? null; }
 */
'''
TS_NODES = '''/*
 * Given:
 * class ListNode { val: number; next: ListNode | null; constructor(val?: number, next?: ListNode | null) }
 * class TreeNode { val: number; left: TreeNode | null; right: TreeNode | null;
 *                  constructor(val?: number, left?: TreeNode | null, right?: TreeNode | null) }
 */
'''


def starter(sig: Signature, lang_id: str) -> str:
    nodes = sig.uses("ListNode") or sig.uses("TreeNode")
    f = sig.function
    if lang_id == "python":
        args = ", ".join(f"{p.name}: {_py_type(p.type)}" for p in sig.params)
        ret = "None" if sig.returns == "void" else _py_type(sig.returns)
        head = PY_NODES if nodes else ""
        return f"{head}class Solution:\n    def {f}(self, {args}) -> {ret}:\n        pass\n"
    if lang_id == "java":
        args = ", ".join(f"{_java_type(p.type)} {p.name}" for p in sig.params)
        ret = "void" if sig.returns == "void" else _java_type(sig.returns)
        head = "import java.util.*;\n\n" + (JAVA_NODES if nodes else "")
        return f"{head}class Solution {{\n    public {ret} {f}({args}) {{\n        \n    }}\n}}\n"
    if lang_id == "cpp":
        args = ", ".join(f"{_cpp_param(p.type)} {p.name}" for p in sig.params)
        ret = "void" if sig.returns == "void" else _cpp_type(sig.returns)
        head = CPP_NODES if nodes else ""
        return f"{head}class Solution {{\npublic:\n    {ret} {f}({args}) {{\n        \n    }}\n}};\n"
    if lang_id == "javascript":
        doc = "".join(f" * @param {{{_ts_type(p.type)}}} {p.name}\n" for p in sig.params)
        ret = "void" if sig.returns == "void" else _ts_type(sig.returns)
        head = JS_NODES if nodes else ""
        params = ", ".join(p.name for p in sig.params)
        return f"{head}/**\n{doc} * @return {{{ret}}}\n */\nvar {f} = function({params}) {{\n    \n}};\n"
    if lang_id == "typescript":
        args = ", ".join(f"{p.name}: {_ts_type(p.type)}" for p in sig.params)
        ret = "void" if sig.returns == "void" else _ts_type(sig.returns)
        head = TS_NODES if nodes else ""
        return f"{head}function {f}({args}): {ret} {{\n    \n}}\n"
    if lang_id == "csharp":
        args = ", ".join(f"{_cs_type(p.type)} {p.name}" for p in sig.params)
        ret = "void" if sig.returns == "void" else _cs_type(sig.returns)
        head = "using System;\nusing System.Collections.Generic;\nusing System.Linq;\n\n" + (CS_NODES if nodes else "")
        return f"{head}public class Solution {{\n    public {ret} {_cs_method(f)}({args}) {{\n        \n    }}\n}}\n"
    if lang_id == "kotlin":
        args = ", ".join(f"{p.name}: {_kt_type(p.type)}" for p in sig.params)
        ret = "" if sig.returns == "void" else f": {_kt_type(sig.returns)}"
        head = KT_NODES if nodes else ""
        return f"{head}class Solution {{\n    fun {f}({args}){ret} {{\n        \n    }}\n}}\n"
    raise SignatureError(f"Function problems can't be solved in {lang_id}.")


# ─── Drivers ─────────────────────────────────────────────────────────────────

PY_DRIVER = r'''
import json, math, os, sys
from collections import deque as _deque

class ListNode:
    def __init__(self, val=0, next=None):
        self.val = val
        self.next = next

class TreeNode:
    def __init__(self, val=0, left=None, right=None):
        self.val = val
        self.left = left
        self.right = right

def _conv(v, t):
    if t == "ListNode":
        head = None
        for x in reversed(v):
            head = ListNode(x, head)
        return head
    if t == "TreeNode":
        if not v:
            return None
        nodes = [None if x is None else TreeNode(x) for x in v]
        queue, k = _deque([nodes[0]]), 1
        while queue and k < len(nodes):
            node = queue.popleft()
            node.left = nodes[k]; k += 1
            if node.left is not None: queue.append(node.left)
            if k < len(nodes):
                node.right = nodes[k]; k += 1
                if node.right is not None: queue.append(node.right)
        return nodes[0]
    if t.endswith("[]"):
        return [_conv(x, t[:-2]) for x in v]
    if t == "double":
        return float(v)
    return v

def _kind(v):
    return type(v).__name__

def _num(v):
    if math.isnan(v): return "NaN"
    if math.isinf(v): return "Infinity" if v > 0 else "-Infinity"
    return repr(float(v))

def _out(v, t, parts):
    if t == "ListNode":
        vals, n = [], 0
        while v is not None:
            n += 1
            if n > %(max_nodes)d: raise ValueError("the returned list is too long or has a cycle")
            vals.append(v.val); v = v.next
        return _out(vals, "int[]", parts)
    if t == "TreeNode":
        vals, queue, n = [], _deque([v]), 0
        while queue:
            node = queue.popleft()
            if node is None:
                vals.append(None); continue
            n += 1
            if n > %(max_nodes)d: raise ValueError("the returned tree is too large or has a cycle")
            vals.append(node.val); queue.append(node.left); queue.append(node.right)
        while vals and vals[-1] is None: vals.pop()
        parts.append("[")
        for i, x in enumerate(vals):
            if i: parts.append(",")
            if x is None: parts.append("null")
            else: _out(x, "int", parts)
        parts.append("]")
        return
    if t.endswith("[]"):
        if not isinstance(v, (list, tuple)):
            raise TypeError(f"expected a list, the function returned {_kind(v)}")
        parts.append("[")
        for i, x in enumerate(v):
            if i: parts.append(",")
            _out(x, t[:-2], parts)
        parts.append("]")
        return
    if t in ("int", "long"):
        if isinstance(v, bool) or not isinstance(v, int):
            raise TypeError(f"expected an int, the function returned {_kind(v)}")
        parts.append(str(v)); return
    if t == "double":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"expected a float, the function returned {_kind(v)}")
        parts.append(_num(v)); return
    if t == "bool":
        if not isinstance(v, bool):
            raise TypeError(f"expected a bool, the function returned {_kind(v)}")
        parts.append("true" if v else "false"); return
    if t in ("char", "string"):
        if not isinstance(v, str):
            raise TypeError(f"expected a str, the function returned {_kind(v)}")
        parts.append(json.dumps(v)); return
    raise TypeError("unknown type " + t)

def _main():
    lines = [l for l in sys.stdin.buffer.read().decode("utf-8").replace("\r\n", "\n").split("\n") if l.strip()]
    types = %(types)s
    args = [_conv(json.loads(l), t) for l, t in zip(lines, types)]
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "solution.py"), encoding="utf-8") as fh:
        code = compile(fh.read(), "solution.py", "exec")
    ns = {"__name__": "solution", "ListNode": ListNode, "TreeNode": TreeNode}
    exec(%(prelude)r, ns)
    exec(code, ns)
    if "Solution" not in ns:
        raise NameError("solution.py must define class Solution")
    result = getattr(ns["Solution"](), %(function)r)(*args)
    %(pick)s
    parts = []
    _out(result, %(result_type)r, parts)
    with open(%(result_file)r, "w", encoding="utf-8") as fh:
        fh.write("".join(parts))

_main()
'''

PY_PRELUDE = ("from typing import *\n"
              "import collections, heapq, bisect, math, itertools, functools, string, re\n"
              "from collections import deque, defaultdict, Counter, OrderedDict\n"
              "from heapq import heappush, heappop, heapify\n"
              "from bisect import bisect_left, bisect_right\n"
              "from functools import cache, lru_cache, reduce\n"
              "from itertools import accumulate, permutations, combinations, product\n"
              "from math import inf, gcd, sqrt, ceil, floor\n")


def _python(code: str, sig: Signature) -> Program:
    types = [p.type for p in sig.params]
    if sig.returns == "void":
        index = [p.name for p in sig.params].index(sig.output)
        pick = f"result = args[{index}]"
    else:
        pick = "pass"
    main = PY_DRIVER % {"max_nodes": MAX_NODES, "types": json.dumps(types), "prelude": PY_PRELUDE,
                        "function": sig.function, "pick": pick, "result_type": sig.result_type,
                        "result_file": RESULT_FILE}
    return Program(main=main, files={"solution.py": code}, check_src="solution.py", output_file=RESULT_FILE)


JS_DRIVER = r'''"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm");
function ListNode(val, next) { this.val = val === undefined ? 0 : val; this.next = next === undefined ? null : next; }
function TreeNode(val, left, right) {
  this.val = val === undefined ? 0 : val; this.left = left === undefined ? null : left; this.right = right === undefined ? null : right;
}
globalThis.ListNode = ListNode; globalThis.TreeNode = TreeNode;
%(library)s
const lines = fs.readFileSync(0, "utf8").replace(/\r\n/g, "\n").split("\n").filter(l => l.trim());
const types = %(types)s;
const __args = types.map((t, i) => __conv(JSON.parse(lines[i]), t));
const code = fs.readFileSync(path.join(__dirname, "solution.js"), "utf8");
vm.runInThisContext(code + "\n;globalThis.__satyankEntry = typeof %(function)s === 'undefined' ? undefined : %(function)s;",
                    { filename: "solution.js" });
const fn = globalThis.__satyankEntry;
if (typeof fn !== "function") throw new ReferenceError("solution.js must define the function %(function)s");
let __result = fn(...__args);
%(pick)s
fs.writeFileSync(%(result_file)s, __out(__result, %(result_type)s));
'''

JS_LIBRARY = r'''
function __conv(v, t) {
  if (t === "ListNode") { let head = null; for (let i = v.length - 1; i >= 0; i--) head = new ListNode(v[i], head); return head; }
  if (t === "TreeNode") {
    if (!v.length) return null;
    const nodes = v.map(x => x === null ? null : new TreeNode(x));
    const root = nodes[0]; const queue = [root]; let i = 1, q = 0;
    while (q < queue.length && i < nodes.length) {
      const node = queue[q++];
      if (i < nodes.length) { node.left = nodes[i++]; if (node.left) queue.push(node.left); }
      if (i < nodes.length) { node.right = nodes[i++]; if (node.right) queue.push(node.right); }
    }
    return root;
  }
  if (t.endsWith("[]")) return v.map(x => __conv(x, t.slice(0, -2)));
  return v;
}
function __kind(v) { return v === null ? "null" : Array.isArray(v) ? "array" : typeof v; }
function __num(v) {
  if (Number.isNaN(v)) return "NaN";
  if (!Number.isFinite(v)) return v > 0 ? "Infinity" : "-Infinity";
  return String(v);
}
function __out(v, t) {
  if (t === "ListNode") {
    const vals = []; let n = 0;
    while (v !== null && v !== undefined) { if (++n > MAX_NODES) throw new RangeError("the returned list is too long or has a cycle"); vals.push(v.val); v = v.next; }
    return __out(vals, "int[]");
  }
  if (t === "TreeNode") {
    const vals = [], queue = [v]; let q = 0, n = 0;
    while (q < queue.length) {
      const node = queue[q++];
      if (node === null || node === undefined) { vals.push(null); continue; }
      if (++n > MAX_NODES) throw new RangeError("the returned tree is too large or has a cycle");
      vals.push(node.val); queue.push(node.left); queue.push(node.right);
    }
    while (vals.length && vals[vals.length - 1] === null) vals.pop();
    return "[" + vals.map(x => x === null ? "null" : __out(x, "int")).join(",") + "]";
  }
  if (t.endsWith("[]")) {
    if (!Array.isArray(v)) throw new TypeError("expected an array, the function returned " + __kind(v));
    return "[" + v.map(x => __out(x, t.slice(0, -2))).join(",") + "]";
  }
  if (t === "int" || t === "long" || t === "double") {
    if (typeof v !== "number") throw new TypeError("expected a number, the function returned " + __kind(v));
    return __num(v);
  }
  if (t === "bool") {
    if (typeof v !== "boolean") throw new TypeError("expected a boolean, the function returned " + __kind(v));
    return v ? "true" : "false";
  }
  if (typeof v !== "string") throw new TypeError("expected a string, the function returned " + __kind(v));
  return JSON.stringify(v);
}
'''


def _js_pick(sig: Signature) -> str:
    if sig.returns == "void":
        index = [p.name for p in sig.params].index(sig.output)
        return f"__result = __args[{index}];"
    return ""


def _javascript(code: str, sig: Signature) -> Program:
    main = JS_DRIVER % {"library": JS_LIBRARY.replace("MAX_NODES", str(MAX_NODES)),
                        "types": json.dumps([p.type for p in sig.params]), "function": sig.function,
                        "pick": _js_pick(sig), "result_file": json.dumps(RESULT_FILE),
                        "result_type": json.dumps(sig.result_type)}
    return Program(main=main, files={"solution.js": code}, check_src="solution.js", output_file=RESULT_FILE)


TS_DRIVER = r'''
// ---- Satyank's driver (after your code, so your line numbers are kept) ----
class ListNode { val: number; next: ListNode | null;
  constructor(val?: number, next?: ListNode | null) { this.val = val === undefined ? 0 : val; this.next = next === undefined ? null : next; } }
class TreeNode { val: number; left: TreeNode | null; right: TreeNode | null;
  constructor(val?: number, left?: TreeNode | null, right?: TreeNode | null) {
    this.val = val === undefined ? 0 : val; this.left = left === undefined ? null : left; this.right = right === undefined ? null : right; } }
const __fs: any = require("fs");
%(library)s
const __lines: string[] = __fs.readFileSync(0, "utf8").replace(/\r\n/g, "\n").split("\n").filter((l: string) => l.trim());
const __types: string[] = %(types)s;
const __args: any[] = __types.map((t, i) => __conv(JSON.parse(__lines[i]), t));
let __result: any = (%(function)s as any)(...__args);
%(pick)s
__fs.writeFileSync(%(result_file)s, __out(__result, %(result_type)s));
'''


def _typescript(code: str, sig: Signature) -> Program:
    # The JavaScript library is valid TypeScript as the judge compiles it (not --strict)
    library = JS_LIBRARY.replace("MAX_NODES", str(MAX_NODES))
    main = code.rstrip("\n") + "\n" + TS_DRIVER % {
        "library": library, "types": json.dumps([p.type for p in sig.params]), "function": sig.function,
        "pick": _js_pick(sig), "result_file": json.dumps(RESULT_FILE), "result_type": json.dumps(sig.result_type)}
    return Program(main=main, output_file=RESULT_FILE)


JAVA_DRIVER = r'''import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

public class Main {
    static final class P {
        final String s; int i = 0;
        P(String s) { this.s = s; }
        void ws() { while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++; }
        Object value() {
            ws();
            char c = s.charAt(i);
            if (c == '[') {
                i++; List<Object> out = new ArrayList<>(); ws();
                if (s.charAt(i) == ']') { i++; return out; }
                while (true) { out.add(value()); ws(); char d = s.charAt(i++); if (d == ']') return out; }
            }
            if (c == '"') {
                i++; StringBuilder b = new StringBuilder();
                while (true) {
                    char d = s.charAt(i++);
                    if (d == '"') return b.toString();
                    if (d != '\\') { b.append(d); continue; }
                    char e = s.charAt(i++);
                    switch (e) {
                        case 'n': b.append('\n'); break; case 't': b.append('\t'); break;
                        case 'r': b.append('\r'); break; case 'b': b.append('\b'); break;
                        case 'f': b.append('\f'); break;
                        case 'u': b.append((char) Integer.parseInt(s.substring(i, i + 4), 16)); i += 4; break;
                        default: b.append(e);
                    }
                }
            }
            if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
            if (s.startsWith("false", i)) { i += 5; return Boolean.FALSE; }
            if (s.startsWith("null", i)) { i += 4; return null; }
            int start = i;
            while (i < s.length() && "+-0123456789.eE".indexOf(s.charAt(i)) >= 0) i++;
            String num = s.substring(start, i);
            if (num.contains(".") || num.contains("e") || num.contains("E")) return Double.parseDouble(num);
            return Long.parseLong(num);
        }
    }

    @SuppressWarnings("unchecked")
    static Object conv(Object v, String t) {
        if (t.equals("ListNode")) {
            List<Object> l = (List<Object>) v; ListNode head = null;
            for (int k = l.size() - 1; k >= 0; k--) head = new ListNode((int) (long) (Long) l.get(k), head);
            return head;
        }
        if (t.equals("TreeNode")) {
            List<Object> l = (List<Object>) v;
            if (l.isEmpty()) return null;
            TreeNode[] nodes = new TreeNode[l.size()];
            for (int k = 0; k < l.size(); k++) if (l.get(k) != null) nodes[k] = new TreeNode((int) (long) (Long) l.get(k));
            ArrayDeque<TreeNode> queue = new ArrayDeque<>(); queue.add(nodes[0]); int k = 1;
            while (!queue.isEmpty() && k < nodes.length) {
                TreeNode node = queue.poll();
                if (k < nodes.length) { node.left = nodes[k++]; if (node.left != null) queue.add(node.left); }
                if (k < nodes.length) { node.right = nodes[k++]; if (node.right != null) queue.add(node.right); }
            }
            return nodes[0];
        }
        if (t.endsWith("[][]")) {
            List<Object> l = (List<Object>) v; String inner = t.substring(0, t.length() - 2);
            Object arr = java.lang.reflect.Array.newInstance(arrayClass(inner), l.size());
            for (int k = 0; k < l.size(); k++) java.lang.reflect.Array.set(arr, k, conv(l.get(k), inner));
            return arr;
        }
        if (t.endsWith("[]")) {
            List<Object> l = (List<Object>) v; String inner = t.substring(0, t.length() - 2); int n = l.size();
            switch (inner) {
                case "int": { int[] a = new int[n]; for (int k = 0; k < n; k++) a[k] = (int) (long) (Long) l.get(k); return a; }
                case "long": { long[] a = new long[n]; for (int k = 0; k < n; k++) a[k] = (Long) l.get(k); return a; }
                case "double": { double[] a = new double[n]; for (int k = 0; k < n; k++) a[k] = ((Number) l.get(k)).doubleValue(); return a; }
                case "bool": { boolean[] a = new boolean[n]; for (int k = 0; k < n; k++) a[k] = (Boolean) l.get(k); return a; }
                case "char": { char[] a = new char[n]; for (int k = 0; k < n; k++) a[k] = ((String) l.get(k)).charAt(0); return a; }
                default: { String[] a = new String[n]; for (int k = 0; k < n; k++) a[k] = (String) l.get(k); return a; }
            }
        }
        switch (t) {
            case "int": return (int) (long) (Long) v;
            case "long": return (Long) v;
            case "double": return ((Number) v).doubleValue();
            case "bool": return (Boolean) v;
            case "char": return ((String) v).charAt(0);
            default: return (String) v;
        }
    }

    static Class<?> arrayClass(String t) {
        switch (t) {
            case "int[]": return int[].class; case "long[]": return long[].class; case "double[]": return double[].class;
            case "bool[]": return boolean[].class; case "char[]": return char[].class; default: return String[].class;
        }
    }

    static void str(StringBuilder b, String s) {
        b.append('"');
        for (int k = 0; k < s.length(); k++) {
            char c = s.charAt(k);
            if (c == '"' || c == '\\') b.append('\\').append(c);
            else if (c < 0x20) b.append(String.format("\\u%%04x", (int) c));
            else b.append(c);
        }
        b.append('"');
    }

    static void num(StringBuilder b, double d) {
        if (Double.isNaN(d)) b.append("NaN");
        else if (Double.isInfinite(d)) b.append(d > 0 ? "Infinity" : "-Infinity");
        else b.append(Double.toString(d));
    }

    static void out(StringBuilder b, Object v, String t) {
        if (t.equals("ListNode")) {
            List<Object> vals = new ArrayList<>(); int n = 0;
            for (ListNode p = (ListNode) v; p != null; p = p.next) {
                if (++n > %(max_nodes)d) throw new IllegalStateException("the returned list is too long or has a cycle");
                vals.add((long) p.val);
            }
            b.append('[');
            for (int k = 0; k < vals.size(); k++) { if (k > 0) b.append(','); b.append(vals.get(k)); }
            b.append(']');
            return;
        }
        if (t.equals("TreeNode")) {
            List<String> vals = new ArrayList<>();
            List<TreeNode> level = new ArrayList<>(); level.add((TreeNode) v); int n = 0;
            int head = 0;
            while (head < level.size()) {
                TreeNode node = level.get(head++);
                if (node == null) { vals.add("null"); continue; }
                if (++n > %(max_nodes)d) throw new IllegalStateException("the returned tree is too large or has a cycle");
                vals.add(Integer.toString(node.val)); level.add(node.left); level.add(node.right);
            }
            int end = vals.size();
            while (end > 0 && vals.get(end - 1).equals("null")) end--;
            b.append('[').append(String.join(",", vals.subList(0, end))).append(']');
            return;
        }
        if (t.endsWith("[]")) {
            if (v == null) throw new NullPointerException("the function returned null instead of an array");
            String inner = t.substring(0, t.length() - 2); int n = java.lang.reflect.Array.getLength(v);
            b.append('[');
            for (int k = 0; k < n; k++) { if (k > 0) b.append(','); out(b, java.lang.reflect.Array.get(v, k), inner); }
            b.append(']');
            return;
        }
        switch (t) {
            case "int": case "long": b.append(((Number) v).longValue()); return;
            case "double": num(b, ((Number) v).doubleValue()); return;
            case "bool": b.append(((Boolean) v) ? "true" : "false"); return;
            case "char": str(b, String.valueOf((char) (Character) v)); return;
            default:
                if (v == null) throw new NullPointerException("the function returned null instead of a string");
                str(b, (String) v);
        }
    }

    public static void main(String[] argv) throws Exception {
        String satyank_text = new String(System.in.readAllBytes(), StandardCharsets.UTF_8).replace("\r\n", "\n");
        List<String> satyank_lines = new ArrayList<>();
        for (String l : satyank_text.split("\n")) if (!l.trim().isEmpty()) satyank_lines.add(l);
        String[] satyank_types = %(types)s;
        Object[] satyank_raw = new Object[satyank_types.length];
        for (int k = 0; k < satyank_types.length; k++) satyank_raw[k] = conv(new P(satyank_lines.get(k)).value(), satyank_types[k]);
%(locals)s
        Solution satyank_solution = new Solution();
        %(call)s
        StringBuilder satyank_out = new StringBuilder();
        out(satyank_out, satyank_result, %(result_type)s);
        Files.write(Paths.get(%(result_file)s), satyank_out.toString().getBytes(StandardCharsets.UTF_8));
    }
}
'''

JAVA_LIST_NODE = """class ListNode {
    int val;
    ListNode next;
    ListNode() {}
    ListNode(int val) { this.val = val; }
    ListNode(int val, ListNode next) { this.val = val; this.next = next; }
}
"""
JAVA_TREE_NODE = """class TreeNode {
    int val;
    TreeNode left;
    TreeNode right;
    TreeNode() {}
    TreeNode(int val) { this.val = val; }
    TreeNode(int val, TreeNode left, TreeNode right) { this.val = val; this.left = left; this.right = right; }
}
"""
JAVA_BOXED = {"int": "Integer", "long": "Long", "double": "Double", "bool": "Boolean", "char": "Character"}


def _java(code: str, sig: Signature) -> Program:
    plain = _strip_java_comments_and_strings(code)
    if JAVA_PACKAGE.search(plain):
        raise SourceProblem("Remove the `package` line at the top of the file.")
    if not re.search(r"\bclass\s+Solution\b", plain):
        raise SourceProblem("Your code must define `class Solution`.")
    if re.search(r"\bpublic\s+(?:final\s+)?class\s+(?!Solution\b)", plain):
        raise SourceProblem("Only class Solution may be public in this file.")
    locals_ = []
    for k, p in enumerate(sig.params):
        jt = _java_type(p.type)
        cast = JAVA_BOXED.get(p.type, jt)
        locals_.append(f"        {jt} {p.name} = ({cast}) satyank_raw[{k}];")
    call_args = ", ".join(p.name for p in sig.params)
    if sig.returns == "void":
        call = f"satyank_solution.{sig.function}({call_args});\n        Object satyank_result = {sig.output};"
    else:
        call = f"Object satyank_result = satyank_solution.{sig.function}({call_args});"
    main = JAVA_DRIVER % {"max_nodes": MAX_NODES,
                          "types": "{" + ", ".join(json.dumps(p.type) for p in sig.params) + "}",
                          "locals": "\n".join(locals_), "call": call,
                          "result_type": json.dumps(sig.result_type), "result_file": json.dumps(RESULT_FILE)}
    files = {"Solution.java": code}
    if not re.search(r"\bclass\s+ListNode\b", plain):
        files["ListNode.java"] = JAVA_LIST_NODE
    if not re.search(r"\bclass\s+TreeNode\b", plain):
        files["TreeNode.java"] = JAVA_TREE_NODE
    return Program(main=main, files=files, values={"class": "Main"}, output_file=RESULT_FILE)


CPP_PRELUDE = r'''#include <bits/stdc++.h>
using namespace std;
struct ListNode { int val; ListNode *next; ListNode() : val(0), next(nullptr) {} ListNode(int x) : val(x), next(nullptr) {}
                  ListNode(int x, ListNode *next) : val(x), next(next) {} };
struct TreeNode { int val; TreeNode *left; TreeNode *right; TreeNode() : val(0), left(nullptr), right(nullptr) {}
                  TreeNode(int x) : val(x), left(nullptr), right(nullptr) {}
                  TreeNode(int x, TreeNode *left, TreeNode *right) : val(x), left(left), right(right) {} };
'''

CPP_DRIVER = r'''
namespace satyank {
struct J { int kind = 0; long long i = 0; double d = 0; bool isint = true; string s; vector<J> a; };  // 0 null 1 num 2 str 3 bool 4 arr
struct P {
    const string &s; size_t p = 0;
    explicit P(const string &s) : s(s) {}
    void ws() { while (p < s.size() && isspace((unsigned char)s[p])) p++; }
    static void utf8(string &o, unsigned c) {
        if (c < 0x80) o += (char)c;
        else if (c < 0x800) { o += (char)(0xC0 | (c >> 6)); o += (char)(0x80 | (c & 63)); }
        else if (c < 0x10000) { o += (char)(0xE0 | (c >> 12)); o += (char)(0x80 | ((c >> 6) & 63)); o += (char)(0x80 | (c & 63)); }
        else { o += (char)(0xF0 | (c >> 18)); o += (char)(0x80 | ((c >> 12) & 63)); o += (char)(0x80 | ((c >> 6) & 63)); o += (char)(0x80 | (c & 63)); }
    }
    J value() {
        ws(); J v; char c = s[p];
        if (c == '[') {
            p++; v.kind = 4; ws();
            if (s[p] == ']') { p++; return v; }
            while (true) { v.a.push_back(value()); ws(); char d = s[p++]; if (d == ']') return v; }
        }
        if (c == '"') {
            p++; v.kind = 2;
            while (true) {
                char d = s[p++];
                if (d == '"') return v;
                if (d != '\\') { v.s += d; continue; }
                char e = s[p++];
                if (e == 'n') v.s += '\n'; else if (e == 't') v.s += '\t'; else if (e == 'r') v.s += '\r';
                else if (e == 'b') v.s += '\b'; else if (e == 'f') v.s += '\f';
                else if (e == 'u') {
                    unsigned cp = stoul(s.substr(p, 4), nullptr, 16); p += 4;
                    if (cp >= 0xD800 && cp < 0xDC00 && s[p] == '\\' && s[p + 1] == 'u') {
                        unsigned lo = stoul(s.substr(p + 2, 4), nullptr, 16); p += 6;
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    }
                    utf8(v.s, cp);
                } else v.s += e;
            }
        }
        if (s.compare(p, 4, "true") == 0) { p += 4; v.kind = 3; v.i = 1; return v; }
        if (s.compare(p, 5, "false") == 0) { p += 5; v.kind = 3; return v; }
        if (s.compare(p, 4, "null") == 0) { p += 4; return v; }
        size_t start = p;
        while (p < s.size() && strchr("+-0123456789.eE", s[p])) p++;
        string num = s.substr(start, p - start); v.kind = 1;
        if (num.find_first_of(".eE") != string::npos) { v.isint = false; v.d = strtod(num.c_str(), nullptr); }
        else { v.i = strtoll(num.c_str(), nullptr, 10); v.d = (double)v.i; }
        return v;
    }
};
inline void conv(const J &j, int &x) { x = (int)j.i; }
inline void conv(const J &j, long long &x) { x = j.i; }
inline void conv(const J &j, double &x) { x = j.isint ? (double)j.i : j.d; }
inline void conv(const J &j, bool &x) { x = j.i != 0; }
inline void conv(const J &j, char &x) { x = j.s.empty() ? '\0' : j.s[0]; }
inline void conv(const J &j, string &x) { x = j.s; }
template <class T> void conv(const J &j, vector<T> &x) { x.resize(j.a.size()); for (size_t k = 0; k < j.a.size(); k++) { T t; conv(j.a[k], t); x[k] = t; } }
inline void conv(const J &j, ListNode *&x) { x = nullptr; for (size_t k = j.a.size(); k-- > 0;) x = new ListNode((int)j.a[k].i, x); }
inline void conv(const J &j, TreeNode *&x) {
    x = nullptr; if (j.a.empty()) return;
    vector<TreeNode *> nodes(j.a.size(), nullptr);
    for (size_t k = 0; k < j.a.size(); k++) if (j.a[k].kind != 0) nodes[k] = new TreeNode((int)j.a[k].i);
    deque<TreeNode *> q{nodes[0]}; size_t k = 1;
    while (!q.empty() && k < nodes.size()) {
        TreeNode *n = q.front(); q.pop_front();
        if (k < nodes.size()) { n->left = nodes[k++]; if (n->left) q.push_back(n->left); }
        if (k < nodes.size()) { n->right = nodes[k++]; if (n->right) q.push_back(n->right); }
    }
    x = nodes[0];
}
inline void out(string &o, int x) { o += to_string(x); }
inline void out(string &o, long long x) { o += to_string(x); }
inline void out(string &o, long x) { o += to_string(x); }
inline void out(string &o, unsigned x) { o += to_string(x); }
inline void out(string &o, unsigned long x) { o += to_string(x); }
inline void out(string &o, unsigned long long x) { o += to_string(x); }
inline void out(string &o, double x) {
    if (std::isnan(x)) { o += "NaN"; return; }
    if (std::isinf(x)) { o += x > 0 ? "Infinity" : "-Infinity"; return; }
    char buf[40]; snprintf(buf, sizeof buf, "%%.17g", x); o += buf;
}
inline void out(string &o, float x) { out(o, (double)x); }
inline void out(string &o, bool x) { o += x ? "true" : "false"; }
inline void outstr(string &o, const string &s) {
    o += '"';
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c < 0x20) { char buf[8]; snprintf(buf, sizeof buf, "\\u%%04x", c); o += buf; }
        else o += (char)c;
    }
    o += '"';
}
inline void out(string &o, char x) { outstr(o, string(1, x)); }
inline void out(string &o, const string &x) { outstr(o, x); }
inline void out(string &o, const vector<bool> &x) { o += '['; for (size_t k = 0; k < x.size(); k++) { if (k) o += ','; out(o, (bool)x[k]); } o += ']'; }
template <class T> void out(string &o, const vector<T> &x) { o += '['; for (size_t k = 0; k < x.size(); k++) { if (k) o += ','; out(o, x[k]); } o += ']'; }
inline void out(string &o, ListNode *x) {
    o += '['; size_t n = 0;
    for (; x; x = x->next) { if (++n > %(max_nodes)d) { fprintf(stderr, "the returned list is too long or has a cycle\n"); exit(1); } if (n > 1) o += ','; out(o, x->val); }
    o += ']';
}
inline void out(string &o, TreeNode *root) {
    vector<TreeNode *> level{root}; vector<string> vals; size_t n = 0;
    for (size_t h = 0; h < level.size(); h++) {
        TreeNode *t = level[h];
        if (!t) { vals.push_back("null"); continue; }
        if (++n > %(max_nodes)d) { fprintf(stderr, "the returned tree is too large or has a cycle\n"); exit(1); }
        vals.push_back(to_string(t->val)); level.push_back(t->left); level.push_back(t->right);
    }
    while (!vals.empty() && vals.back() == "null") vals.pop_back();
    o += '['; for (size_t k = 0; k < vals.size(); k++) { if (k) o += ','; o += vals[k]; } o += ']';
}
}  // namespace satyank

int main() {
    using namespace satyank;
    std::ios::sync_with_stdio(false);
    string satyank_text((istreambuf_iterator<char>(cin)), istreambuf_iterator<char>());
    vector<string> satyank_lines; string satyank_line; istringstream satyank_in(satyank_text);
    while (getline(satyank_in, satyank_line)) {
        if (!satyank_line.empty() && satyank_line.back() == '\r') satyank_line.pop_back();
        if (satyank_line.find_first_not_of(" \t") != string::npos) satyank_lines.push_back(satyank_line);
    }
%(locals)s
    Solution *satyank_solution = new Solution();
    %(call)s
    string satyank_o;
    out(satyank_o, satyank_result);
    FILE *satyank_f = fopen(%(result_file)s, "wb");
    fwrite(satyank_o.data(), 1, satyank_o.size(), satyank_f);
    fclose(satyank_f);
    return 0;
}
'''


def _cpp(code: str, sig: Signature) -> Program:
    locals_ = []
    for k, p in enumerate(sig.params):
        locals_.append(f"    {_cpp_type(p.type)} {p.name}; conv(P(satyank_lines[{k}]).value(), {p.name});")
    call_args = ", ".join(p.name for p in sig.params)
    if sig.returns == "void":
        call = f"satyank_solution->{sig.function}({call_args});\n    auto &satyank_result = {sig.output};"
    else:
        call = f"auto satyank_result = satyank_solution->{sig.function}({call_args});"
    driver = CPP_DRIVER % {"max_nodes": MAX_NODES, "locals": "\n".join(locals_), "call": call,
                           "result_file": json.dumps(RESULT_FILE)}
    main = CPP_PRELUDE + '#line 1 "solution.cpp"\n' + code.rstrip("\n") + '\n#line 1 "driver.cpp"\n' + driver
    return Program(main=main, output_file=RESULT_FILE)


# ─── C# ──────────────────────────────────────────────────────────────────────

CS_TYPES = {"int": "int", "long": "long", "double": "double", "bool": "bool", "char": "char", "string": "string",
            "ListNode": "ListNode", "TreeNode": "TreeNode"}
KT_TYPES = {"int": "Int", "long": "Long", "double": "Double", "bool": "Boolean", "char": "Char", "string": "String",
            "ListNode": "ListNode?", "TreeNode": "TreeNode?"}
KT_ARRAYS = {"int": "IntArray", "long": "LongArray", "double": "DoubleArray", "bool": "BooleanArray", "char": "CharArray",
             "string": "Array<String>"}


def _cs_type(t: str) -> str:
    return CS_TYPES[_base(t)] + "[]" * _depth(t)


def _kt_type(t: str) -> str:
    if t in NODES or _depth(t) == 0:
        return KT_TYPES[t]
    inner = KT_ARRAYS[_base(t)]
    return inner if _depth(t) == 1 else f"Array<{inner}>"


def _cs_method(name: str) -> str:
    """C# methods are PascalCase (as LeetCode writes them): twoSum -> TwoSum."""
    return name[:1].upper() + name[1:]


CS_NODES = '''/*
 * Given:
 * public class ListNode { public int val; public ListNode next;
 *     public ListNode(int val = 0, ListNode next = null) { ... } }
 * public class TreeNode { public int val; public TreeNode left; public TreeNode right;
 *     public TreeNode(int val = 0, TreeNode left = null, TreeNode right = null) { ... } }
 */
'''
KT_NODES = '''/*
 * Given:
 * class ListNode(var `val`: Int) { var next: ListNode? = null }
 * class TreeNode(var `val`: Int) { var left: TreeNode? = null; var right: TreeNode? = null }
 */
'''

CS_LIST_NODE = """public class ListNode {
    public int val;
    public ListNode next;
    public ListNode(int val = 0, ListNode next = null) { this.val = val; this.next = next; }
}
"""
CS_TREE_NODE = """public class TreeNode {
    public int val;
    public TreeNode left;
    public TreeNode right;
    public TreeNode(int val = 0, TreeNode left = null, TreeNode right = null) { this.val = val; this.left = left; this.right = right; }
}
"""
KT_LIST_NODE = "class ListNode(var `val`: Int) {\n    var next: ListNode? = null\n}\n"
KT_TREE_NODE = "class TreeNode(var `val`: Int) {\n    var left: TreeNode? = null\n    var right: TreeNode? = null\n}\n"

CS_DRIVER = r'''using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

static class SatyankDriver
{
    sealed class P
    {
        readonly string s; int i;
        public P(string s) { this.s = s; }
        void Ws() { while (i < s.Length && char.IsWhiteSpace(s[i])) i++; }
        public object Value()
        {
            Ws();
            char c = s[i];
            if (c == '[')
            {
                i++; var o = new List<object>(); Ws();
                if (s[i] == ']') { i++; return o; }
                while (true) { o.Add(Value()); Ws(); char d = s[i++]; if (d == ']') return o; }
            }
            if (c == '"')
            {
                i++; var b = new StringBuilder();
                while (true)
                {
                    char d = s[i++];
                    if (d == '"') return b.ToString();
                    if (d != '\\') { b.Append(d); continue; }
                    char e = s[i++];
                    switch (e)
                    {
                        case 'n': b.Append('\n'); break; case 't': b.Append('\t'); break;
                        case 'r': b.Append('\r'); break; case 'b': b.Append('\b'); break;
                        case 'f': b.Append('\f'); break;
                        case 'u': b.Append((char)Convert.ToInt32(s.Substring(i, 4), 16)); i += 4; break;
                        default: b.Append(e); break;
                    }
                }
            }
            if (string.CompareOrdinal(s, i, "true", 0, 4) == 0) { i += 4; return true; }
            if (string.CompareOrdinal(s, i, "false", 0, 5) == 0) { i += 5; return false; }
            if (string.CompareOrdinal(s, i, "null", 0, 4) == 0) { i += 4; return null; }
            int start = i;
            while (i < s.Length && "+-0123456789.eE".IndexOf(s[i]) >= 0) i++;
            string num = s.Substring(start, i - start);
            if (num.IndexOfAny(new[] { '.', 'e', 'E' }) >= 0) return double.Parse(num, CultureInfo.InvariantCulture);
            return long.Parse(num, CultureInfo.InvariantCulture);
        }
    }

    static Type Elem(string t)
    {
        switch (t)
        {
            case "int": return typeof(int); case "long": return typeof(long); case "double": return typeof(double);
            case "bool": return typeof(bool); case "char": return typeof(char); case "string": return typeof(string);
            case "int[]": return typeof(int[]); case "long[]": return typeof(long[]); case "double[]": return typeof(double[]);
            case "bool[]": return typeof(bool[]); case "char[]": return typeof(char[]); default: return typeof(string[]);
        }
    }

    static object Conv(object v, string t)
    {
        if (t == "ListNode")
        {
            var l = (List<object>)v; ListNode head = null;
            for (int k = l.Count - 1; k >= 0; k--) head = new ListNode((int)(long)l[k], head);
            return head;
        }
        if (t == "TreeNode")
        {
            var l = (List<object>)v;
            if (l.Count == 0) return null;
            var nodes = new TreeNode[l.Count];
            for (int k = 0; k < l.Count; k++) if (l[k] != null) nodes[k] = new TreeNode((int)(long)l[k]);
            var queue = new Queue<TreeNode>(); queue.Enqueue(nodes[0]); int j = 1;
            while (queue.Count > 0 && j < nodes.Length)
            {
                var node = queue.Dequeue();
                if (j < nodes.Length) { node.left = nodes[j++]; if (node.left != null) queue.Enqueue(node.left); }
                if (j < nodes.Length) { node.right = nodes[j++]; if (node.right != null) queue.Enqueue(node.right); }
            }
            return nodes[0];
        }
        if (t.EndsWith("[]"))
        {
            var l = (List<object>)v; string inner = t.Substring(0, t.Length - 2);
            Array a = Array.CreateInstance(Elem(inner), l.Count);
            for (int k = 0; k < l.Count; k++) a.SetValue(Conv(l[k], inner), k);
            return a;
        }
        switch (t)
        {
            case "int": return (int)(long)v;
            case "long": return (long)v;
            case "double": return Convert.ToDouble(v, CultureInfo.InvariantCulture);
            case "bool": return (bool)v;
            case "char": return ((string)v)[0];
            default: return (string)v;
        }
    }

    static void Str(StringBuilder b, string s)
    {
        b.Append('"');
        foreach (char c in s)
        {
            if (c == '"' || c == '\\') b.Append('\\').Append(c);
            else if (c < 0x20) b.Append("\\u").Append(((int)c).ToString("x4"));
            else b.Append(c);
        }
        b.Append('"');
    }

    static void Num(StringBuilder b, double d)
    {
        if (double.IsNaN(d)) b.Append("NaN");
        else if (double.IsInfinity(d)) b.Append(d > 0 ? "Infinity" : "-Infinity");
        else
        {
            string r = d.ToString("R", CultureInfo.InvariantCulture);
            b.Append(r);
            if (r.IndexOfAny(new[] { '.', 'E', 'e' }) < 0) b.Append(".0");
        }
    }

    static void Out(StringBuilder b, object v, string t)
    {
        if (t == "ListNode")
        {
            b.Append('['); int n = 0;
            for (var p = (ListNode)v; p != null; p = p.next)
            {
                if (++n > %(max_nodes)d) throw new InvalidOperationException("the returned list is too long or has a cycle");
                if (n > 1) b.Append(',');
                b.Append(p.val.ToString(CultureInfo.InvariantCulture));
            }
            b.Append(']');
            return;
        }
        if (t == "TreeNode")
        {
            var vals = new List<string>(); var level = new List<TreeNode> { (TreeNode)v }; int head = 0, n = 0;
            while (head < level.Count)
            {
                var node = level[head++];
                if (node == null) { vals.Add("null"); continue; }
                if (++n > %(max_nodes)d) throw new InvalidOperationException("the returned tree is too large or has a cycle");
                vals.Add(node.val.ToString(CultureInfo.InvariantCulture)); level.Add(node.left); level.Add(node.right);
            }
            int end = vals.Count;
            while (end > 0 && vals[end - 1] == "null") end--;
            b.Append('[').Append(string.Join(",", vals.GetRange(0, end))).Append(']');
            return;
        }
        if (t.EndsWith("[]"))
        {
            if (v == null) throw new NullReferenceException("the function returned null instead of an array");
            var a = (Array)v; string inner = t.Substring(0, t.Length - 2);
            b.Append('[');
            for (int k = 0; k < a.Length; k++) { if (k > 0) b.Append(','); Out(b, a.GetValue(k), inner); }
            b.Append(']');
            return;
        }
        switch (t)
        {
            case "int": case "long": b.Append(Convert.ToInt64(v).ToString(CultureInfo.InvariantCulture)); return;
            case "double": Num(b, Convert.ToDouble(v)); return;
            case "bool": b.Append((bool)v ? "true" : "false"); return;
            case "char": Str(b, ((char)v).ToString()); return;
            default:
                if (v == null) throw new NullReferenceException("the function returned null instead of a string");
                Str(b, (string)v); return;
        }
    }

    public static void Main()
    {
        string satyank_text = Console.In.ReadToEnd().Replace("\r\n", "\n");
        var satyank_lines = new List<string>();
        foreach (var l in satyank_text.Split('\n')) if (l.Trim().Length > 0) satyank_lines.Add(l);
        string[] satyank_types = %(types)s;
        var satyank_raw = new object[satyank_types.Length];
        for (int k = 0; k < satyank_types.Length; k++) satyank_raw[k] = Conv(new P(satyank_lines[k]).Value(), satyank_types[k]);
%(locals)s
        var satyank_solution = new Solution();
        %(call)s
        var satyank_out = new StringBuilder();
        Out(satyank_out, satyank_result, %(result_type)s);
        File.WriteAllText(%(result_file)s, satyank_out.ToString(), new UTF8Encoding(false));
    }
}
'''


def _csharp(code: str, sig: Signature) -> Program:
    plain = _strip_java_comments_and_strings(code)
    if not re.search(r"\bclass\s+Solution\b", plain):
        raise SourceProblem("Your code must define `class Solution`.")
    locals_ = [f"        {_cs_type(p.type)} {p.name} = ({_cs_type(p.type)}) satyank_raw[{k}];"
               for k, p in enumerate(sig.params)]
    method = _cs_method(sig.function)
    call_args = ", ".join(p.name for p in sig.params)
    if sig.returns == "void":
        call = f"satyank_solution.{method}({call_args});\n        object satyank_result = {sig.output};"
    else:
        call = f"object satyank_result = satyank_solution.{method}({call_args});"
    main = CS_DRIVER % {"max_nodes": MAX_NODES,
                        "types": "{ " + ", ".join(json.dumps(p.type) for p in sig.params) + " }",
                        "locals": "\n".join(locals_), "call": call,
                        "result_type": json.dumps(sig.result_type), "result_file": json.dumps(RESULT_FILE)}
    files = {"Solution.cs": code}
    if not re.search(r"\bclass\s+ListNode\b", plain):
        files["ListNode.cs"] = CS_LIST_NODE
    if not re.search(r"\bclass\s+TreeNode\b", plain):
        files["TreeNode.cs"] = CS_TREE_NODE
    return Program(main=main, files=files, output_file=RESULT_FILE)


# ─── Kotlin ──────────────────────────────────────────────────────────────────

KT_DRIVER = r'''import java.io.File

private class SatyankParser(val s: String) {
    var i = 0
    fun ws() { while (i < s.length && s[i].isWhitespace()) i++ }
    fun value(): Any? {
        ws()
        val c = s[i]
        if (c == '[') {
            i++; val out = ArrayList<Any?>(); ws()
            if (s[i] == ']') { i++; return out }
            while (true) { out.add(value()); ws(); val d = s[i++]; if (d == ']') return out }
        }
        if (c == '"') {
            i++; val b = StringBuilder()
            while (true) {
                val d = s[i++]
                if (d == '"') return b.toString()
                if (d != '\\') { b.append(d); continue }
                when (val e = s[i++]) {
                    'n' -> b.append('\n'); 't' -> b.append('\t'); 'r' -> b.append('\r')
                    'b' -> b.append('\b'); 'f' -> b.append('\u000c')
                    'u' -> { b.append(s.substring(i, i + 4).toInt(16).toChar()); i += 4 }
                    else -> b.append(e)
                }
            }
        }
        if (s.startsWith("true", i)) { i += 4; return true }
        if (s.startsWith("false", i)) { i += 5; return false }
        if (s.startsWith("null", i)) { i += 4; return null }
        val start = i
        while (i < s.length && "+-0123456789.eE".indexOf(s[i]) >= 0) i++
        val num = s.substring(start, i)
        return if (num.any { it == '.' || it == 'e' || it == 'E' }) num.toDouble() else num.toLong()
    }
}

@Suppress("UNCHECKED_CAST")
private fun satyankConv(v: Any?, t: String): Any? {
    if (t == "ListNode") {
        val l = v as List<Any?>; var head: ListNode? = null
        for (k in l.indices.reversed()) { val node = ListNode((l[k] as Long).toInt()); node.next = head; head = node }
        return head
    }
    if (t == "TreeNode") {
        val l = v as List<Any?>
        if (l.isEmpty()) return null
        val nodes = arrayOfNulls<TreeNode>(l.size)
        for (k in l.indices) if (l[k] != null) nodes[k] = TreeNode((l[k] as Long).toInt())
        val queue = ArrayDeque<TreeNode?>(); queue.add(nodes[0]); var k = 1
        while (queue.isNotEmpty() && k < nodes.size) {
            val node = queue.removeFirst()!!
            if (k < nodes.size) { node.left = nodes[k++]; if (node.left != null) queue.add(node.left) }
            if (k < nodes.size) { node.right = nodes[k++]; if (node.right != null) queue.add(node.right) }
        }
        return nodes[0]
    }
    if (t.endsWith("[][]")) {
        val l = v as List<Any?>; val inner = t.dropLast(2)
        return when (inner) {
            "int[]" -> Array(l.size) { satyankConv(l[it], inner) as IntArray }
            "long[]" -> Array(l.size) { satyankConv(l[it], inner) as LongArray }
            "double[]" -> Array(l.size) { satyankConv(l[it], inner) as DoubleArray }
            "bool[]" -> Array(l.size) { satyankConv(l[it], inner) as BooleanArray }
            "char[]" -> Array(l.size) { satyankConv(l[it], inner) as CharArray }
            else -> Array(l.size) { satyankConv(l[it], inner) as Array<String> }
        }
    }
    if (t.endsWith("[]")) {
        val l = v as List<Any?>
        return when (t.dropLast(2)) {
            "int" -> IntArray(l.size) { (l[it] as Long).toInt() }
            "long" -> LongArray(l.size) { l[it] as Long }
            "double" -> DoubleArray(l.size) { (l[it] as Number).toDouble() }
            "bool" -> BooleanArray(l.size) { l[it] as Boolean }
            "char" -> CharArray(l.size) { (l[it] as String)[0] }
            else -> Array(l.size) { l[it] as String }
        }
    }
    return when (t) {
        "int" -> (v as Long).toInt()
        "long" -> v as Long
        "double" -> (v as Number).toDouble()
        "bool" -> v as Boolean
        "char" -> (v as String)[0]
        else -> v as String
    }
}

private fun satyankStr(b: StringBuilder, s: String) {
    b.append('"')
    for (c in s) {
        if (c == '"' || c == '\\') b.append('\\').append(c)
        else if (c.code < 0x20) b.append(String.format("\\u%%04x", c.code))
        else b.append(c)
    }
    b.append('"')
}

private fun satyankNum(b: StringBuilder, d: Double) {
    if (d.isNaN()) b.append("NaN")
    else if (d.isInfinite()) b.append(if (d > 0) "Infinity" else "-Infinity")
    else b.append(d.toString())
}

private fun satyankOut(b: StringBuilder, v: Any?, t: String) {
    if (t == "ListNode") {
        b.append('['); var p = v as ListNode?; var n = 0
        while (p != null) {
            if (++n > %(max_nodes)d) throw IllegalStateException("the returned list is too long or has a cycle")
            if (n > 1) b.append(',')
            b.append(p.`val`); p = p.next
        }
        b.append(']'); return
    }
    if (t == "TreeNode") {
        val vals = ArrayList<String>(); val level = ArrayList<TreeNode?>(); level.add(v as TreeNode?)
        var head = 0; var n = 0
        while (head < level.size) {
            val node = level[head++]
            if (node == null) { vals.add("null"); continue }
            if (++n > %(max_nodes)d) throw IllegalStateException("the returned tree is too large or has a cycle")
            vals.add(node.`val`.toString()); level.add(node.left); level.add(node.right)
        }
        var end = vals.size
        while (end > 0 && vals[end - 1] == "null") end--
        b.append('[').append(vals.subList(0, end).joinToString(",")).append(']'); return
    }
    if (t.endsWith("[]")) {
        if (v == null) throw NullPointerException("the function returned null instead of an array")
        val inner = t.dropLast(2); val n = java.lang.reflect.Array.getLength(v)
        b.append('[')
        for (k in 0 until n) { if (k > 0) b.append(','); satyankOut(b, java.lang.reflect.Array.get(v, k), inner) }
        b.append(']'); return
    }
    when (t) {
        "int", "long" -> b.append((v as Number).toLong())
        "double" -> satyankNum(b, (v as Number).toDouble())
        "bool" -> b.append(if (v as Boolean) "true" else "false")
        "char" -> satyankStr(b, (v as Char).toString())
        else -> {
            if (v == null) throw NullPointerException("the function returned null instead of a string")
            satyankStr(b, v as String)
        }
    }
}

fun main() {
    val satyankText = System.`in`.readBytes().toString(Charsets.UTF_8).replace("\r\n", "\n")
    val satyankLines = satyankText.split("\n").filter { it.isNotBlank() }
    val satyankTypes = arrayOf(%(types)s)
    val satyankRaw = Array<Any?>(satyankTypes.size) { satyankConv(SatyankParser(satyankLines[it]).value(), satyankTypes[it]) }
%(locals)s
    val satyankSolution = Solution()
    %(call)s
    val satyankOutText = StringBuilder()
    satyankOut(satyankOutText, satyankResult, %(result_type)s)
    File(%(result_file)s).writeBytes(satyankOutText.toString().toByteArray(Charsets.UTF_8))
}
'''


def _kotlin(code: str, sig: Signature) -> Program:
    plain = _strip_java_comments_and_strings(code)
    if re.search(r"^\s*package\s", plain, re.MULTILINE):
        raise SourceProblem("Remove the `package` line at the top of the file.")
    if not re.search(r"\bclass\s+Solution\b", plain):
        raise SourceProblem("Your code must define `class Solution`.")
    locals_ = [f"    val {p.name} = satyankRaw[{k}] as {_kt_type(p.type)}" for k, p in enumerate(sig.params)]
    call_args = ", ".join(p.name for p in sig.params)
    if sig.returns == "void":
        call = f"satyankSolution.{sig.function}({call_args})\n    val satyankResult: Any? = {sig.output}"
    else:
        call = f"val satyankResult: Any? = satyankSolution.{sig.function}({call_args})"
    main = KT_DRIVER % {"max_nodes": MAX_NODES, "types": ", ".join(json.dumps(p.type) for p in sig.params),
                        "locals": "\n".join(locals_), "call": call,
                        "result_type": json.dumps(sig.result_type), "result_file": json.dumps(RESULT_FILE)}
    files = {"Solution.kt": code}
    if not re.search(r"\bclass\s+ListNode\b", plain):
        files["ListNode.kt"] = KT_LIST_NODE
    if not re.search(r"\bclass\s+TreeNode\b", plain):
        files["TreeNode.kt"] = KT_TREE_NODE
    return Program(main=main, files=files, output_file=RESULT_FILE)


BUILDERS = {"python": _python, "javascript": _javascript, "typescript": _typescript, "java": _java, "cpp": _cpp,
            "csharp": _csharp, "kotlin": _kotlin}


def program_builder(sig: Signature):
    """For judge(program_builder=...): wraps the student's code with the language's driver."""
    def build(code: str, lang: Language) -> Program:
        builder = BUILDERS.get(lang.id)
        if builder is None:
            raise SourceProblem(f"This problem can't be solved in {lang.name}.")
        return builder(code, sig)
    return build
