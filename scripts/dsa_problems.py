"""A set of classic DSA problems for trying out Satyank's Code module.

    python scripts/dsa_problems.py --out dsa-problems     # problem packages (ZIPs) to import
    python scripts/dsa_problems.py --import-as kunal      # straight into that teacher's problem bank

Each problem has a statement, samples, small and large hidden tests, correct solutions in
C++, Python and Java, and wrong solutions with the verdict each must get (a brute force
that is too slow, an int that overflows, recursion that is too deep ...). The expected
answers are computed here in Python, independently of the solutions, so validation
cross-checks both. Tests are random but seeded: every run builds the same packages.

With --import-as, the problems are imported, validated on this computer's judge (this
takes a few minutes) and marked ready when every check passes. A problem whose title is
already in that teacher's bank is skipped.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import heapq
import io
import json
import random
import sqlite3
import sys
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# ─── Shared source snippets ──────────────────────────────────────────────────

CPP_HEAD = "#include <bits/stdc++.h>\nusing namespace std;\n"
CPP_FAST = "    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n"

JAVA_READER = """
    static final DataInputStream IN = new DataInputStream(new BufferedInputStream(System.in, 1 << 16));
    static int peek() throws IOException { return IN.read(); }
    static long nextLong() throws IOException {
        int c = IN.read();
        while (c != '-' && (c < '0' || c > '9')) c = IN.read();
        boolean neg = c == '-';
        if (neg) c = IN.read();
        long r = 0;
        while (c >= '0' && c <= '9') { r = r * 10 + (c - '0'); c = IN.read(); }
        return neg ? -r : r;
    }
    static int nextInt() throws IOException { return (int) nextLong(); }
    static String next() throws IOException {
        int c = IN.read();
        while (c == ' ' || c == '\\n' || c == '\\r' || c == '\\t') c = IN.read();
        StringBuilder sb = new StringBuilder();
        while (c != -1 && c != ' ' && c != '\\n' && c != '\\r' && c != '\\t') { sb.append((char) c); c = IN.read(); }
        return sb.toString();
    }
"""


def java_main(body: str, extra: str = "") -> str:
    return ("import java.io.*;\nimport java.util.*;\n\npublic class Main {" + JAVA_READER + extra +
            "\n    public static void main(String[] args) throws IOException {\n" + body + "    }\n}\n")


# ─── Problem description ─────────────────────────────────────────────────────

class Problem:
    def __init__(self, key: str, title: str, difficulty: str, tags: List[str], statement: str,
                 samples: List[str], small: List[str], large: List[str], solve: Callable[[str], str],
                 solutions: List[Tuple[str, str, str, str]], kind: str = "stdio",
                 signature: Optional[dict] = None, checker: Optional[dict] = None, time_limit_ms: int = 2000):
        self.key, self.title, self.difficulty, self.tags = key, title, difficulty, tags
        self.statement, self.kind, self.signature, self.checker = statement, kind, signature, checker
        self.samples, self.small, self.large, self.solve = samples, small, large, solve
        self.solutions = solutions          # (name, language, expected verdict, source); the first is the main one
        self.time_limit_ms = time_limit_ms


def ints(*xs) -> str:
    return " ".join(str(x) for x in xs)


PROBLEMS: List[Problem] = []

# ─── 1. Sum of two numbers ───────────────────────────────────────────────────

def _p_sum() -> Problem:
    r = random.Random(1)
    small = [ints(r.randint(-1000, 1000), r.randint(-1000, 1000)) + "\n" for _ in range(4)]
    big = 10 ** 18
    large = [ints(big, big) + "\n", ints(-big, -big) + "\n", ints(big, -big) + "\n"] + \
            [ints(r.randint(-big, big), r.randint(-big, big)) + "\n" for _ in range(3)]
    return Problem(
        "sum", "Sum of Two Numbers", "easy", ["math", "warm-up"],
        """Read two integers $a$ and $b$ and print $a + b$.

### Input
One line with two integers $a$ and $b$.

### Output
Print $a + b$.

### Constraints
- $-10^{18} \\le a, b \\le 10^{18}$

Watch the size of the numbers: the sum does not fit in a 32-bit integer.
""",
        ["2 3\n", "-7 10\n"], small, large,
        lambda s: str(sum(map(int, s.split()))),
        [("Reference", "cpp", "AC", CPP_HEAD + "int main() {\n    long long a, b;\n    cin >> a >> b;\n    cout << a + b << \"\\n\";\n}\n"),
         ("Python", "python", "AC", "a, b = map(int, input().split())\nprint(a + b)\n"),
         ("Java", "java", "AC", "import java.util.*;\n\npublic class Main {\n    public static void main(String[] args) {\n"
                                "        Scanner in = new Scanner(System.in);\n        long a = in.nextLong(), b = in.nextLong();\n"
                                "        System.out.println(a + b);\n    }\n}\n"),
         ("32-bit int (overflows)", "cpp", "WA", CPP_HEAD + "int main() {\n    int a, b;\n    cin >> a >> b;\n    cout << a + b << \"\\n\";\n}\n")])


PROBLEMS.append(_p_sum())

# ─── 2. Maximum subarray sum ─────────────────────────────────────────────────

def _arr(n: int, lo: int, hi: int, r: random.Random) -> str:
    return f"{n}\n" + " ".join(str(r.randint(lo, hi)) for _ in range(n)) + "\n"


def _solve_kadane(s: str) -> str:
    a = list(map(int, s.split()))[1:]
    best, cur = a[0], 0
    for x in a:
        cur = max(x, cur + x)
        best = max(best, cur)
    return str(best)


def _p_kadane() -> Problem:
    r = random.Random(2)
    small = [_arr(r.randint(1, 1000), -1000, 1000, r) for _ in range(4)] + ["1\n-5\n", "3\n-3 -1 -2\n"]
    large = [_arr(200_000, -10 ** 9, 10 ** 9, r), _arr(200_000, 1, 10 ** 9, r),
             _arr(200_000, -10 ** 9, -1, r), _arr(200_000, -10 ** 9 // 2, 10 ** 9, r)]
    return Problem(
        "max-subarray", "Maximum Subarray Sum", "medium", ["array", "dynamic programming", "kadane"],
        """Given an array of $n$ integers, find the largest sum of a **non-empty** contiguous subarray.

### Input
The first line has $n$. The second line has $n$ integers $a_1, \\dots, a_n$.

### Output
Print the largest sum.

### Constraints
- $1 \\le n \\le 2 \\cdot 10^5$
- $-10^9 \\le a_i \\le 10^9$

An $O(n^2)$ solution passes only the small tests.
""",
        ["5\n-2 1 -3 4 -1\n", "8\n-2 1 -3 4 -1 2 1 -5\n"], small, large, _solve_kadane,
        [("Kadane", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n;\n    long long best = LLONG_MIN, cur = 0;\n"
          "    for (int i = 0; i < n; i++) { long long x; cin >> x; cur = max(x, cur + x); best = max(best, cur); }\n"
          "    cout << best << \"\\n\";\n}\n"),
         ("Kadane", "python", "AC", "import sys\n\ndata = sys.stdin.buffer.read().split()\nbest, cur = None, 0\n"
          "for x in map(int, data[1:]):\n    cur = x if cur + x < x else cur + x\n    if best is None or cur > best:\n        best = cur\nprint(best)\n"),
         ("Kadane", "java", "AC", java_main(
             "        int n = nextInt();\n        long best = Long.MIN_VALUE, cur = 0;\n"
             "        for (int i = 0; i < n; i++) { long x = nextLong(); cur = Math.max(x, cur + x); best = Math.max(best, cur); }\n"
             "        System.out.println(best);\n")),
         ("Every subarray, O(n^2)", "cpp", "TLE", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n; vector<long long> a(n); for (auto &x : a) cin >> x;\n    long long best = LLONG_MIN;\n"
          "    for (int i = 0; i < n; i++) { long long s = 0; for (int j = i; j < n; j++) { s += a[j]; best = max(best, s); } }\n"
          "    cout << best << \"\\n\";\n}\n"),
         ("32-bit sums (overflow)", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n; int best = INT_MIN, cur = 0;\n"
          "    for (int i = 0; i < n; i++) { int x; cin >> x; cur = max(x, cur + x); best = max(best, cur); }\n"
          "    cout << best << \"\\n\";\n}\n")])


PROBLEMS.append(_p_kadane())

# ─── 3. First occurrence (binary search) ─────────────────────────────────────

def _search_case(n: int, q: int, spread: int, r: random.Random) -> str:
    a = sorted(r.randint(-spread, spread) for _ in range(n))
    qs = [r.choice(a) if r.random() < 0.6 else r.randint(-spread - 2, spread + 2) for _ in range(q)]
    return f"{n} {q}\n{' '.join(map(str, a))}\n{' '.join(map(str, qs))}\n"


def _solve_search(s: str) -> str:
    t = list(map(int, s.split()))
    n, q = t[0], t[1]
    a, qs = t[2:2 + n], t[2 + n:2 + n + q]
    out = []
    for x in qs:
        i = bisect.bisect_left(a, x)
        out.append(str(i + 1) if i < n and a[i] == x else "-1")
    return "\n".join(out)


def _p_search() -> Problem:
    r = random.Random(3)
    small = [_search_case(r.randint(1, 100), r.randint(1, 100), 20, r) for _ in range(4)]
    large = [_search_case(200_000, 200_000, 10 ** 9, r), _search_case(200_000, 200_000, 1000, r),
             _search_case(200_000, 200_000, 5, r)]
    return Problem(
        "first-occurrence", "First Occurrence", "easy", ["binary search", "array"],
        """You are given a sorted (non-decreasing) array of $n$ integers and $q$ queries. For each
query $x$, print the position (counting from 1) of the **first** element equal to $x$, or
$-1$ if $x$ is not in the array.

### Input
The first line has $n$ and $q$. The second line has the array. The third line has the $q$ queries.

### Output
One line per query.

### Constraints
- $1 \\le n, q \\le 2 \\cdot 10^5$
- $-10^9 \\le a_i, x \\le 10^9$
""",
        ["6 4\n1 2 2 2 5 9\n2 5 3 1\n"], small, large, _solve_search,
        [("lower_bound", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n, q; cin >> n >> q; vector<long long> a(n); for (auto &x : a) cin >> x;\n    string out;\n"
          "    while (q--) { long long x; cin >> x; auto it = lower_bound(a.begin(), a.end(), x);\n"
          "        out += (it != a.end() && *it == x) ? to_string(it - a.begin() + 1) : string(\"-1\"); out += '\\n'; }\n"
          "    cout << out;\n}\n"),
         ("bisect", "python", "AC", "import sys\nfrom bisect import bisect_left\n\nt = sys.stdin.buffer.read().split()\n"
          "n, q = int(t[0]), int(t[1])\na = list(map(int, t[2:2 + n]))\nout = []\nfor x in map(int, t[2 + n:2 + n + q]):\n"
          "    i = bisect_left(a, x)\n    out.append(str(i + 1) if i < n and a[i] == x else '-1')\nprint('\\n'.join(out))\n"),
         ("Binary search", "java", "AC", java_main(
             "        int n = nextInt(), q = nextInt(); long[] a = new long[n];\n        for (int i = 0; i < n; i++) a[i] = nextLong();\n"
             "        StringBuilder sb = new StringBuilder();\n"
             "        while (q-- > 0) { long x = nextLong(); int lo = 0, hi = n;\n"
             "            while (lo < hi) { int mid = (lo + hi) >>> 1; if (a[mid] < x) lo = mid + 1; else hi = mid; }\n"
             "            sb.append(lo < n && a[lo] == x ? lo + 1 : -1).append('\\n'); }\n"
             "        System.out.print(sb);\n")),
         ("Linear scan", "cpp", "TLE", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n, q; cin >> n >> q; vector<long long> a(n); for (auto &x : a) cin >> x;\n"
          "    while (q--) { long long x; cin >> x; int ans = -1; for (int i = 0; i < n; i++) if (a[i] == x) { ans = i + 1; break; }\n"
          "        cout << ans << '\\n'; }\n}\n"),
         ("Any occurrence, not the first", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n, q; cin >> n >> q; vector<long long> a(n); for (auto &x : a) cin >> x;\n"
          "    while (q--) { long long x; cin >> x; int lo = 0, hi = n - 1, ans = -1;\n"
          "        while (lo <= hi) { int mid = (lo + hi) / 2; if (a[mid] == x) { ans = mid + 1; break; } if (a[mid] < x) lo = mid + 1; else hi = mid - 1; }\n"
          "        cout << ans << '\\n'; }\n}\n")])


PROBLEMS.append(_p_search())

# ─── 4. Balanced brackets ────────────────────────────────────────────────────

PAIRS = {")": "(", "]": "[", "}": "{"}


def _balanced(length: int, r: random.Random) -> str:
    out, stack = [], []
    while len(out) + len(stack) < length:
        if stack and (r.random() < 0.5 or len(out) + len(stack) + 2 > length):
            out.append({"(": ")", "[": "]", "{": "}"}[stack.pop()])
        else:
            c = r.choice("([{")
            stack.append(c)
            out.append(c)
    while stack:
        out.append({"(": ")", "[": "]", "{": "}"}[stack.pop()])
    return "".join(out)


def _bracket_case(t: int, max_len: int, r: random.Random) -> str:
    lines = []
    for _ in range(t):
        s = list(_balanced(2 * r.randint(1, max_len // 2), r))
        kind = r.random()
        if kind < 0.3 and len(s) >= 2:      # swap two characters: often interleaved, like ([)]
            i = r.randrange(len(s) - 1)
            s[i], s[i + 1] = s[i + 1], s[i]
        elif kind < 0.45:                   # change one character
            s[r.randrange(len(s))] = r.choice("()[]{}")
        lines.append("".join(s))
    return f"{t}\n" + "\n".join(lines) + "\n"


def _solve_brackets(s: str) -> str:
    out = []
    for line in s.split("\n")[1:]:
        if not line:
            continue
        st = []
        ok = True
        for c in line:
            if c in "([{":
                st.append(c)
            elif not st or st.pop() != PAIRS[c]:
                ok = False
                break
        out.append("YES" if ok and not st else "NO")
    return "\n".join(out)


def _p_brackets() -> Problem:
    r = random.Random(4)
    small = [_bracket_case(50, 20, r) for _ in range(3)] + ["4\n([)]\n((\n)(\n{[()()]}\n"]
    large = [_bracket_case(10, 100_000, r), _bracket_case(1000, 1000, r),
             "1\n" + "(" * 500_000 + ")" * 500_000 + "\n", "1\n" + "[(" * 250_000 + "])" * 250_000 + "\n"]
    return Problem(
        "brackets", "Balanced Brackets", "easy", ["stack", "string"],
        """A string of brackets `()[]{}` is **balanced** if every opening bracket is closed by the
same kind of bracket, in the right order. For each string, print `YES` if it is balanced and
`NO` otherwise.

### Input
The first line has $t$. Each of the next $t$ lines has one non-empty string of brackets.

### Output
`YES` or `NO` for each string, one per line.

### Constraints
- The total length of all strings is at most $10^6$.
""",
        ["3\n()[]{}\n([)]\n{[]}\n"], small, large, _solve_brackets,
        [("Stack", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int t; cin >> t; string s, out;\n    while (t--) { cin >> s; string st; bool ok = true;\n"
          "        for (char c : s) { if (c == '(' || c == '[' || c == '{') st.push_back(c);\n"
          "            else { char want = c == ')' ? '(' : c == ']' ? '[' : '{'; if (st.empty() || st.back() != want) { ok = false; break; } st.pop_back(); } }\n"
          "        out += (ok && st.empty()) ? \"YES\\n\" : \"NO\\n\"; }\n    cout << out;\n}\n"),
         ("Stack", "python", "AC", "import sys\n\nlines = sys.stdin.read().split()\nmatch = {')': '(', ']': '[', '}': '{'}\nout = []\n"
          "for s in lines[1:]:\n    st = []\n    ok = True\n    for c in s:\n        if c in '([{':\n            st.append(c)\n"
          "        elif not st or st.pop() != match[c]:\n            ok = False\n            break\n"
          "    out.append('YES' if ok and not st else 'NO')\nprint('\\n'.join(out))\n"),
         ("Counts each kind (ignores order)", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int t; cin >> t; string s;\n    while (t--) { cin >> s; int a = 0, b = 0, c = 0; bool ok = true;\n"
          "        for (char ch : s) { a += ch == '(' ? 1 : ch == ')' ? -1 : 0; b += ch == '[' ? 1 : ch == ']' ? -1 : 0;\n"
          "            c += ch == '{' ? 1 : ch == '}' ? -1 : 0; if (a < 0 || b < 0 || c < 0) ok = false; }\n"
          "        cout << ((ok && !a && !b && !c) ? \"YES\" : \"NO\") << '\\n'; }\n}\n")])


PROBLEMS.append(_p_brackets())

# ─── 5. Longest increasing subsequence ───────────────────────────────────────

def _solve_lis(s: str) -> str:
    a = list(map(int, s.split()))[1:]
    tails: List[int] = []
    for x in a:
        i = bisect.bisect_left(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return str(len(tails))


def _p_lis() -> Problem:
    r = random.Random(5)
    small = [_arr(r.randint(1, 1000), -100, 100, r) for _ in range(4)] + ["1\n7\n", "4\n3 3 3 3\n"]
    large = [_arr(200_000, -10 ** 9, 10 ** 9, r), _arr(200_000, 0, 50, r),
             "200000\n" + " ".join(map(str, range(200_000))) + "\n",
             "200000\n" + " ".join(map(str, range(200_000, 0, -1))) + "\n"]
    return Problem(
        "lis", "Longest Increasing Subsequence", "medium", ["dynamic programming", "binary search"],
        """Find the length of the longest **strictly** increasing subsequence of an array. A
subsequence keeps the order of the array but may skip elements.

### Input
The first line has $n$. The second line has $n$ integers.

### Output
Print the length.

### Constraints
- $1 \\le n \\le 2 \\cdot 10^5$
- $-10^9 \\le a_i \\le 10^9$

The $O(n^2)$ dynamic programme passes only the small tests; aim for $O(n \\log n)$.
""",
        ["8\n10 9 2 5 3 7 101 18\n"], small, large, _solve_lis,
        [("Patience sorting", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n; vector<long long> t;\n"
          "    for (int i = 0; i < n; i++) { long long x; cin >> x; auto it = lower_bound(t.begin(), t.end(), x); if (it == t.end()) t.push_back(x); else *it = x; }\n"
          "    cout << t.size() << \"\\n\";\n}\n"),
         ("bisect", "python", "AC", "import sys\nfrom bisect import bisect_left\n\nt = []\n"
          "for x in map(int, sys.stdin.buffer.read().split()[1:]):\n    i = bisect_left(t, x)\n"
          "    if i == len(t):\n        t.append(x)\n    else:\n        t[i] = x\nprint(len(t))\n"),
         ("Patience sorting", "java", "AC", java_main(
             "        int n = nextInt(); long[] t = new long[n]; int len = 0;\n"
             "        for (int i = 0; i < n; i++) { long x = nextLong(); int lo = 0, hi = len;\n"
             "            while (lo < hi) { int mid = (lo + hi) >>> 1; if (t[mid] < x) lo = mid + 1; else hi = mid; }\n"
             "            t[lo] = x; if (lo == len) len++; }\n        System.out.println(len);\n")),
         ("O(n^2) DP", "cpp", "TLE", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n; vector<long long> a(n); for (auto &x : a) cin >> x; vector<int> d(n, 1); int best = 0;\n"
          "    for (int i = 0; i < n; i++) { for (int j = 0; j < i; j++) if (a[j] < a[i]) d[i] = max(d[i], d[j] + 1); best = max(best, d[i]); }\n"
          "    cout << best << \"\\n\";\n}\n"),
         ("Non-strict (upper_bound)", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; cin >> n; vector<long long> t;\n"
          "    for (int i = 0; i < n; i++) { long long x; cin >> x; auto it = upper_bound(t.begin(), t.end(), x); if (it == t.end()) t.push_back(x); else *it = x; }\n"
          "    cout << t.size() << \"\\n\";\n}\n")])


PROBLEMS.append(_p_lis())

# ─── 6. Shortest path in a grid (BFS) ────────────────────────────────────────

def _grid_case(n: int, m: int, walls: float, r: random.Random, snake: bool = False) -> str:
    g = [["#" if r.random() < walls else "." for _ in range(m)] for _ in range(n)]
    if snake:
        g = [["." for _ in range(m)] for _ in range(n)]
        for i in range(1, n, 2):
            gap = m - 1 if (i // 2) % 2 == 0 else 0
            for j in range(m):
                if j != gap:
                    g[i][j] = "#"
    free = [(i, j) for i in range(n) for j in range(m) if g[i][j] == "."]
    if len(free) < 2:
        g[0][0], g[n - 1][m - 1] = ".", "."
        free = [(0, 0), (n - 1, m - 1)] if (n, m) != (1, 1) else [(0, 0)]
    if snake:
        s, t = (0, 0), (n - 1, m - 1) if (n - 1) % 2 == 0 else (n - 2, 0)
    else:
        s, t = r.sample(free, 2)
    g[s[0]][s[1]], g[t[0]][t[1]] = "S", "T"
    return f"{n} {m}\n" + "\n".join("".join(row) for row in g) + "\n"


def _solve_grid(s: str) -> str:
    lines = s.split("\n")
    n, m = map(int, lines[0].split())
    g = "".join(lines[1:1 + n])
    start, goal = g.index("S"), g.index("T")
    dist = [-1] * (n * m)
    dist[start] = 0
    q = deque([start])
    while q:
        v = q.popleft()
        if v == goal:
            break
        i, j = divmod(v, m)
        for u, ok in ((v - m, i > 0), (v + m, i < n - 1), (v - 1, j > 0), (v + 1, j < m - 1)):
            if ok and dist[u] < 0 and g[u] != "#":
                dist[u] = dist[v] + 1
                q.append(u)
    return str(dist[goal])


def _p_grid() -> Problem:
    r = random.Random(6)
    small = [_grid_case(r.randint(2, 10), r.randint(2, 10), 0.3, r) for _ in range(5)] + ["1 3\nS#T\n"]
    large = [_grid_case(1000, 1000, 0.3, r), _grid_case(1000, 1000, 0.45, r), _grid_case(999, 1000, 0, r, snake=True),
             _grid_case(1000, 1000, 0.1, r)]
    bfs_cpp = CPP_HEAD + "int main() {\n" + CPP_FAST + """    int n, m; cin >> n >> m; vector<string> g(n); for (auto &row : g) cin >> row;
    int s = -1, t = -1; for (int i = 0; i < n; i++) for (int j = 0; j < m; j++) { if (g[i][j] == 'S') s = i * m + j; if (g[i][j] == 'T') t = i * m + j; }
    vector<int> d(n * m, -1); deque<int> q; d[s] = 0; q.push_back(s);
    DIRS
    while (!q.empty()) { int v = q.front(); q.pop_front(); int i = v / m, j = v % m;
        for (auto [di, dj] : dirs) { int a = i + di, b = j + dj; if (a < 0 || b < 0 || a >= n || b >= m || g[a][b] == '#' || d[a * m + b] >= 0) continue;
            d[a * m + b] = d[v] + 1; q.push_back(a * m + b); } }
    cout << d[t] << "\\n";
}
"""
    return Problem(
        "grid-bfs", "Shortest Path in a Grid", "medium", ["graph", "bfs", "grid"],
        """A grid has free cells `.`, walls `#`, a start `S` and a target `T`. In one step you
can move up, down, left or right to a free cell (not diagonally). Print the smallest number
of steps from `S` to `T`, or $-1$ if `T` can't be reached.

### Input
The first line has $n$ and $m$. Each of the next $n$ lines has $m$ characters.

### Output
The number of steps, or $-1$.

### Constraints
- $1 \\le n, m \\le 1000$
- There is exactly one `S` and one `T`.
""",
        ["3 4\nS..#\n.#..\n...T\n", "2 2\nS#\n#T\n"], small, large, _solve_grid,
        [("BFS", "cpp", "AC", bfs_cpp.replace("DIRS", "int dirs[4][2] = {{1,0},{-1,0},{0,1},{0,-1}};")),
         ("BFS", "python", "AC", """import sys
from collections import deque

data = sys.stdin.read().split()
n, m = int(data[0]), int(data[1])
g = ''.join(data[2:2 + n])
s, t = g.index('S'), g.index('T')
dist = [-1] * (n * m)
dist[s] = 0
q = deque([s])
while q:
    v = q.popleft()
    if v == t:
        break
    i, j = divmod(v, m)
    d = dist[v] + 1
    for u, ok in ((v - m, i > 0), (v + m, i < n - 1), (v - 1, j > 0), (v + 1, j < m - 1)):
        if ok and dist[u] < 0 and g[u] != '#':
            dist[u] = d
            q.append(u)
print(dist[t])
"""),
         ("BFS", "java", "AC", java_main("""        int n = nextInt(), m = nextInt(); char[] g = new char[n * m];
        for (int i = 0; i < n; i++) { String row = next(); for (int j = 0; j < m; j++) g[i * m + j] = row.charAt(j); }
        int s = 0, t = 0; for (int v = 0; v < n * m; v++) { if (g[v] == 'S') s = v; if (g[v] == 'T') t = v; }
        int[] d = new int[n * m]; Arrays.fill(d, -1); int[] q = new int[n * m]; int head = 0, tail = 0; d[s] = 0; q[tail++] = s;
        while (head < tail) { int v = q[head++]; int i = v / m, j = v % m;
            int[] us = {i > 0 ? v - m : -1, i < n - 1 ? v + m : -1, j > 0 ? v - 1 : -1, j < m - 1 ? v + 1 : -1};
            for (int u : us) if (u >= 0 && d[u] < 0 && g[u] != '#') { d[u] = d[v] + 1; q[tail++] = u; } }
        System.out.println(d[t]);
""")),
         ("Moves diagonally too", "cpp", "WA", bfs_cpp.replace(
             "DIRS", "int dirs[8][2] = {{1,0},{-1,0},{0,1},{0,-1},{1,1},{1,-1},{-1,1},{-1,-1}};"))])


PROBLEMS.append(_p_grid())

# ─── 7. Shortest paths with weights (Dijkstra) ───────────────────────────────

def _graph_case(n: int, m: int, maxw: int, r: random.Random, path: bool = False) -> str:
    edges = []
    if path:
        edges = [(i, i + 1, maxw) for i in range(1, n)]
    while len(edges) < m:
        u, v = r.randint(1, n), r.randint(1, n)
        edges.append((u, v, r.randint(1, maxw)))
    return f"{n} {len(edges)}\n" + "\n".join(f"{u} {v} {w}" for u, v, w in edges) + "\n"


def _solve_dijkstra(s: str) -> str:
    t = list(map(int, s.split()))
    n, m = t[0], t[1]
    adj: List[List[Tuple[int, int]]] = [[] for _ in range(n + 1)]
    for k in range(m):
        u, v, w = t[2 + 3 * k:5 + 3 * k]
        adj[u].append((v, w))
        adj[v].append((u, w))
    dist = [-1] * (n + 1)
    pq = [(0, 1)]
    while pq:
        d, v = heapq.heappop(pq)
        if dist[v] >= 0:
            continue
        dist[v] = d
        for u, w in adj[v]:
            if dist[u] < 0:
                heapq.heappush(pq, (d + w, u))
    return " ".join(map(str, dist[1:]))


def _p_dijkstra() -> Problem:
    r = random.Random(7)
    small = [_graph_case(r.randint(1, 10), r.randint(0, 20), 100, r) for _ in range(5)]
    large = [_graph_case(100_000, 200_000, 10 ** 9, r), _graph_case(100_000, 60_000, 10 ** 9, r),
             _graph_case(100_000, 100_000, 10 ** 9, r, path=True)]
    return Problem(
        "dijkstra", "Shortest Routes", "medium", ["graph", "shortest paths", "dijkstra"],
        """A country has $n$ cities and $m$ two-way roads; each road has a length. For every city,
print the length of the shortest route from city 1, or $-1$ if it can't be reached.

### Input
The first line has $n$ and $m$. Each of the next $m$ lines has $u$, $v$ and $w$: a road of
length $w$ between cities $u$ and $v$ (there may be several roads between two cities, and
roads from a city to itself).

### Output
One line with $n$ numbers: the distances to cities $1, \\dots, n$.

### Constraints
- $1 \\le n \\le 10^5$, $0 \\le m \\le 2 \\cdot 10^5$
- $1 \\le w \\le 10^9$
""",
        ["4 4\n1 2 5\n1 3 1\n3 2 2\n2 4 10\n", "3 1\n1 2 7\n"], small, large, _solve_dijkstra,
        [("Dijkstra", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST + """    int n, m; cin >> n >> m; vector<vector<pair<int,long long>>> adj(n + 1);
    for (int i = 0; i < m; i++) { int u, v; long long w; cin >> u >> v >> w; adj[u].push_back({v, w}); adj[v].push_back({u, w}); }
    vector<long long> d(n + 1, -1); priority_queue<pair<long long,int>, vector<pair<long long,int>>, greater<>> pq; pq.push({0, 1});
    while (!pq.empty()) { auto [dv, v] = pq.top(); pq.pop(); if (d[v] >= 0) continue; d[v] = dv;
        for (auto [u, w] : adj[v]) if (d[u] < 0) pq.push({dv + w, u}); }
    for (int i = 1; i <= n; i++) cout << d[i] << (i == n ? '\\n' : ' ');
}
"""),
         ("heapq", "python", "AC", """import sys
import heapq

t = sys.stdin.buffer.read().split()
n, m = int(t[0]), int(t[1])
adj = [[] for _ in range(n + 1)]
for k in range(m):
    u, v, w = int(t[2 + 3 * k]), int(t[3 + 3 * k]), int(t[4 + 3 * k])
    adj[u].append((v, w))
    adj[v].append((u, w))
dist = [-1] * (n + 1)
pq = [(0, 1)]
while pq:
    d, v = heapq.heappop(pq)
    if dist[v] >= 0:
        continue
    dist[v] = d
    for u, w in adj[v]:
        if dist[u] < 0:
            heapq.heappush(pq, (d + w, u))
print(' '.join(map(str, dist[1:])))
"""),
         ("Dijkstra", "java", "AC", java_main("""        int n = nextInt(), m = nextInt();
        int[] head = new int[n + 1], nxt = new int[2 * m], to = new int[2 * m]; long[] wt = new long[2 * m]; Arrays.fill(head, -1);
        for (int i = 0; i < m; i++) { int u = nextInt(), v = nextInt(); long w = nextLong();
            to[2 * i] = v; wt[2 * i] = w; nxt[2 * i] = head[u]; head[u] = 2 * i;
            to[2 * i + 1] = u; wt[2 * i + 1] = w; nxt[2 * i + 1] = head[v]; head[v] = 2 * i + 1; }
        long[] d = new long[n + 1]; Arrays.fill(d, -1);
        PriorityQueue<long[]> pq = new PriorityQueue<>((a, b) -> Long.compare(a[0], b[0])); pq.add(new long[]{0, 1});
        while (!pq.isEmpty()) { long[] top = pq.poll(); int v = (int) top[1]; if (d[v] >= 0) continue; d[v] = top[0];
            for (int e = head[v]; e >= 0; e = nxt[e]) if (d[to[e]] < 0) pq.add(new long[]{top[0] + wt[e], to[e]}); }
        StringBuilder sb = new StringBuilder(); for (int i = 1; i <= n; i++) sb.append(d[i]).append(i == n ? '\\n' : ' ');
        System.out.print(sb);
""")),
         ("32-bit distances (overflow)", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST + """    int n, m; cin >> n >> m; vector<vector<pair<int,int>>> adj(n + 1);
    for (int i = 0; i < m; i++) { int u, v, w; cin >> u >> v >> w; adj[u].push_back({v, w}); adj[v].push_back({u, w}); }
    vector<int> d(n + 1, -1); priority_queue<pair<int,int>, vector<pair<int,int>>, greater<>> pq; pq.push({0, 1});
    while (!pq.empty()) { auto [dv, v] = pq.top(); pq.pop(); if (d[v] >= 0) continue; d[v] = dv;
        for (auto [u, w] : adj[v]) if (d[u] < 0) pq.push({dv + w, u}); }
    for (int i = 1; i <= n; i++) cout << d[i] << (i == n ? '\\n' : ' ');
}
""")])


PROBLEMS.append(_p_dijkstra())

# ─── 8. Connected components ─────────────────────────────────────────────────

def _components_case(n: int, m: int, r: random.Random, chain: bool = False) -> str:
    edges = [(i, i + 1) for i in range(1, n)] if chain else []
    while len(edges) < m:
        edges.append((r.randint(1, n), r.randint(1, n)))
    return f"{n} {len(edges)}\n" + "\n".join(f"{u} {v}" for u, v in edges) + "\n"


def _solve_components(s: str) -> str:
    t = list(map(int, s.split()))
    n, m = t[0], t[1]
    parent = list(range(n + 1))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    count = n
    for k in range(m):
        a, b = find(t[2 + 2 * k]), find(t[3 + 2 * k])
        if a != b:
            parent[a] = b
            count -= 1
    return str(count)


def _p_components() -> Problem:
    r = random.Random(8)
    small = [_components_case(r.randint(1, 20), r.randint(0, 15), r) for _ in range(5)]
    large = [_components_case(200_000, 150_000, r), _components_case(200_000, 200_000, r, chain=True),
             _components_case(200_000, 0, r)]
    return Problem(
        "components", "Friend Groups", "easy", ["graph", "union-find", "dfs"],
        """There are $n$ people and $m$ friendships. Friends of friends are in the same group.
How many groups are there?

### Input
The first line has $n$ and $m$. Each of the next $m$ lines has two people $u$ and $v$ who
are friends.

### Output
The number of groups.

### Constraints
- $1 \\le n \\le 2 \\cdot 10^5$, $0 \\le m \\le 2 \\cdot 10^5$

A chain of $2 \\cdot 10^5$ friendships is among the tests: deep recursion may overflow.
""",
        ["5 3\n1 2\n2 3\n4 5\n", "3 0\n"], small, large, _solve_components,
        [("Union-find", "cpp", "AC", CPP_HEAD + """vector<int> p;
int find(int x) { while (p[x] != x) { p[x] = p[p[x]]; x = p[x]; } return x; }
int main() {
""" + CPP_FAST + """    int n, m; cin >> n >> m; p.resize(n + 1); iota(p.begin(), p.end(), 0); int c = n;
    while (m--) { int u, v; cin >> u >> v; u = find(u); v = find(v); if (u != v) { p[u] = v; c--; } }
    cout << c << "\\n";
}
"""),
         ("Union-find", "python", "AC", """import sys

t = sys.stdin.buffer.read().split()
n, m = int(t[0]), int(t[1])
p = list(range(n + 1))
def find(x):
    while p[x] != x:
        p[x] = p[p[x]]
        x = p[x]
    return x
c = n
for k in range(m):
    a, b = find(int(t[2 + 2 * k])), find(int(t[3 + 2 * k]))
    if a != b:
        p[a] = b
        c -= 1
print(c)
"""),
         ("Iterative DFS", "java", "AC", java_main("""        int n = nextInt(), m = nextInt();
        int[] head = new int[n + 1], nxt = new int[2 * m], to = new int[2 * m]; Arrays.fill(head, -1);
        for (int i = 0; i < m; i++) { int u = nextInt(), v = nextInt();
            to[2 * i] = v; nxt[2 * i] = head[u]; head[u] = 2 * i; to[2 * i + 1] = u; nxt[2 * i + 1] = head[v]; head[v] = 2 * i + 1; }
        boolean[] seen = new boolean[n + 1]; int[] stack = new int[n + 1]; int c = 0;
        for (int s = 1; s <= n; s++) { if (seen[s]) continue; c++; int top = 0; stack[top++] = s; seen[s] = true;
            while (top > 0) { int v = stack[--top]; for (int e = head[v]; e >= 0; e = nxt[e]) if (!seen[to[e]]) { seen[to[e]] = true; stack[top++] = to[e]; } } }
        System.out.println(c);
""")),
         ("Recursive DFS (too deep for Python)", "python", "RE", """import sys

t = sys.stdin.buffer.read().split()
n, m = int(t[0]), int(t[1])
adj = [[] for _ in range(n + 1)]
for k in range(m):
    u, v = int(t[2 + 2 * k]), int(t[3 + 2 * k])
    adj[u].append(v)
    adj[v].append(u)
seen = [False] * (n + 1)
def dfs(v):
    seen[v] = True
    for u in adj[v]:
        if not seen[u]:
            dfs(u)
c = 0
for s in range(1, n + 1):
    if not seen[s]:
        c += 1
        dfs(s)
print(c)
""")])


PROBLEMS.append(_p_components())

# ─── 9. 0/1 knapsack ─────────────────────────────────────────────────────────

def _knap_case(n: int, cap: int, r: random.Random, max_weight: int = 0) -> str:
    items = [(r.randint(1, max_weight or cap), r.randint(1, 10 ** 9)) for _ in range(n)]
    return f"{n} {cap}\n" + "\n".join(f"{w} {v}" for w, v in items) + "\n"


def _solve_knap(s: str) -> str:
    t = list(map(int, s.split()))
    n, cap = t[0], t[1]
    dp = [0] * (cap + 1)
    for k in range(n):
        w, v = t[2 + 2 * k], t[3 + 2 * k]
        for c in range(cap, w - 1, -1):
            if dp[c - w] + v > dp[c]:
                dp[c] = dp[c - w] + v
    return str(dp[cap])


def _p_knapsack() -> Problem:
    r = random.Random(9)
    small = [_knap_case(r.randint(1, 15), r.randint(1, 100), r) for _ in range(5)]
    # Many light items: far too many subsets fit, so trying each one can't finish
    large = [_knap_case(100, 50_000, r), _knap_case(100, 50_000, r, max_weight=2000),
             _knap_case(100, 50_000, r, max_weight=600), _knap_case(100, 1000, r)]
    return Problem(
        "knapsack", "0/1 Knapsack", "medium", ["dynamic programming"],
        """You have $n$ items; item $i$ weighs $w_i$ and is worth $v_i$. Choose items with total
weight at most $W$ and the largest total worth. Each item can be taken at most once.

### Input
The first line has $n$ and $W$. Each of the next $n$ lines has $w_i$ and $v_i$.

### Output
The largest total worth.

### Constraints
- $1 \\le n \\le 100$, $1 \\le W \\le 5 \\cdot 10^4$
- $1 \\le w_i \\le W$, $1 \\le v_i \\le 10^9$
""",
        ["3 50\n10 60\n20 100\n30 120\n", "1 5\n6 100\n"], small, large, _solve_knap,
        [("DP over weight", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n, W; cin >> n >> W; vector<long long> dp(W + 1, 0);\n"
          "    for (int i = 0; i < n; i++) { int w; long long v; cin >> w >> v; for (int c = W; c >= w; c--) dp[c] = max(dp[c], dp[c - w] + v); }\n"
          "    cout << dp[W] << \"\\n\";\n}\n"),
         ("DP over weight", "python", "AC", """import sys

t = list(map(int, sys.stdin.buffer.read().split()))
n, cap = t[0], t[1]
dp = [0] * (cap + 1)
for k in range(n):
    w, v = t[2 + 2 * k], t[3 + 2 * k]
    # one slice per item: each new value comes from the previous row
    shifted = [a + v for a in dp[:cap - w + 1]]
    dp[w:] = [b if b > a else a for a, b in zip(dp[w:], shifted)]
print(dp[cap])
"""),
         ("DP over weight", "java", "AC", java_main(
             "        int n = nextInt(), W = nextInt(); long[] dp = new long[W + 1];\n"
             "        for (int i = 0; i < n; i++) { int w = nextInt(); long v = nextLong(); for (int c = W; c >= w; c--) dp[c] = Math.max(dp[c], dp[c - w] + v); }\n"
             "        System.out.println(dp[W]);\n")),
         ("Greedy by worth per weight", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST +
          "    int n; long long W; cin >> n >> W; vector<pair<long long,long long>> a(n); for (auto &[w, v] : a) cin >> w >> v;\n"
          "    sort(a.begin(), a.end(), [](auto &x, auto &y) { return (long double)x.second / x.first > (long double)y.second / y.first; });\n"
          "    long long total = 0; for (auto [w, v] : a) if (w <= W) { W -= w; total += v; }\n    cout << total << \"\\n\";\n}\n"),
         ("Try every subset", "cpp", "TLE", CPP_HEAD + """int n; long long best = 0; vector<long long> w, v;
void go(int i, long long cap, long long val) { if (i == n) { best = max(best, val); return; } go(i + 1, cap, val); if (w[i] <= cap) go(i + 1, cap - w[i], val + v[i]); }
int main() {
    long long W; cin >> n >> W; w.resize(n); v.resize(n); for (int i = 0; i < n; i++) cin >> w[i] >> v[i];
    go(0, W, 0); cout << best << "\\n";
}
""")])


PROBLEMS.append(_p_knapsack())

# ─── 10. Longest common subsequence ──────────────────────────────────────────

def _lcs_case(n: int, m: int, alphabet: str, r: random.Random) -> str:
    return "".join(r.choice(alphabet) for _ in range(n)) + "\n" + "".join(r.choice(alphabet) for _ in range(m)) + "\n"


def _solve_lcs(s: str) -> str:
    a, b = s.split()
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0]
        for j, cb in enumerate(b):
            cur.append(prev[j] + 1 if ch == cb else (cur[j] if cur[j] > prev[j + 1] else prev[j + 1]))
        prev = cur
    return str(prev[-1])


def _p_lcs() -> Problem:
    r = random.Random(10)
    small = [_lcs_case(r.randint(1, 12), r.randint(1, 12), "abc", r) for _ in range(5)]
    large = [_lcs_case(2000, 2000, "ab", r), _lcs_case(2000, 2000, "abcdefghijklmnopqrstuvwxyz", r),
             _lcs_case(2000, 1500, "acgt", r)]
    return Problem(
        "lcs", "Longest Common Subsequence", "medium", ["dynamic programming", "string"],
        """Print the length of the longest string that is a subsequence of both $s$ and $t$.

### Input
Two lines: $s$ and $t$, of lowercase letters.

### Output
The length of their longest common subsequence.

### Constraints
- $1 \\le |s|, |t| \\le 2000$
""",
        ["abcde\nace\n", "abc\ndef\n"], small, large, _solve_lcs,
        [("DP", "cpp", "AC", CPP_HEAD + "int main() {\n    string a, b; cin >> a >> b; int n = a.size(), m = b.size();\n"
          "    vector<vector<int>> d(n + 1, vector<int>(m + 1, 0));\n"
          "    for (int i = 1; i <= n; i++) for (int j = 1; j <= m; j++) d[i][j] = a[i-1] == b[j-1] ? d[i-1][j-1] + 1 : max(d[i-1][j], d[i][j-1]);\n"
          "    cout << d[n][m] << \"\\n\";\n}\n"),
         ("DP, two rows", "python", "AC", """a, b = input().strip(), input().strip()
prev = [0] * (len(b) + 1)
for ch in a:
    cur = [0]
    for j, cb in enumerate(b):
        cur.append(prev[j] + 1 if ch == cb else (cur[j] if cur[j] > prev[j + 1] else prev[j + 1]))
    prev = cur
print(prev[-1])
"""),
         ("DP", "java", "AC", java_main(
             "        String a = next(), b = next(); int n = a.length(), m = b.length(); int[][] d = new int[n + 1][m + 1];\n"
             "        for (int i = 1; i <= n; i++) for (int j = 1; j <= m; j++) d[i][j] = a.charAt(i-1) == b.charAt(j-1) ? d[i-1][j-1] + 1 : Math.max(d[i-1][j], d[i][j-1]);\n"
             "        System.out.println(d[n][m]);\n")),
         ("Plain recursion", "cpp", "TLE", CPP_HEAD + """string a, b;
int go(int i, int j) { if (i == (int)a.size() || j == (int)b.size()) return 0; if (a[i] == b[j]) return 1 + go(i + 1, j + 1); return max(go(i + 1, j), go(i, j + 1)); }
int main() { cin >> a >> b; cout << go(0, 0) << "\\n"; }
""")])


PROBLEMS.append(_p_lcs())

# ─── 11. Course order (topological sort) ─────────────────────────────────────

def _topo_case(n: int, m: int, r: random.Random, cycle: bool = False) -> str:
    order = list(range(1, n + 1))
    r.shuffle(order)
    pos = {v: i for i, v in enumerate(order)}
    edges = set()
    while len(edges) < m:
        u, v = r.randint(1, n), r.randint(1, n)
        if u != v:
            edges.add((u, v) if pos[u] < pos[v] else (v, u))
    edges = list(edges)
    if cycle and n >= 2:
        chain = [order[i] for i in sorted(r.sample(range(n), min(n, 5)))]
        edges += list(zip(chain, chain[1:])) + [(chain[-1], chain[0])]
    r.shuffle(edges)
    return f"{n} {len(edges)}\n" + "\n".join(f"{u} {v}" for u, v in edges) + "\n"


def _solve_topo(s: str) -> str:
    t = list(map(int, s.split()))
    n, m = t[0], t[1]
    adj: List[List[int]] = [[] for _ in range(n + 1)]
    indeg = [0] * (n + 1)
    for k in range(m):
        u, v = t[2 + 2 * k], t[3 + 2 * k]
        adj[u].append(v)
        indeg[v] += 1
    pq = [v for v in range(1, n + 1) if indeg[v] == 0]
    heapq.heapify(pq)
    out = []
    while pq:
        v = heapq.heappop(pq)
        out.append(v)
        for u in adj[v]:
            indeg[u] -= 1
            if indeg[u] == 0:
                heapq.heappush(pq, u)
    return " ".join(map(str, out)) if len(out) == n else "IMPOSSIBLE"


def _p_topo() -> Problem:
    r = random.Random(11)
    small = [_topo_case(r.randint(1, 8), 0, r) for _ in range(2)] + \
            [_topo_case(8, r.randint(1, 15), r) for _ in range(3)] + [_topo_case(8, 6, r, cycle=True)]
    large = [_topo_case(100_000, 200_000, r), _topo_case(100_000, 50_000, r), _topo_case(100_000, 150_000, r, cycle=True)]
    return Problem(
        "course-order", "Course Order", "medium", ["graph", "topological sort", "heap"],
        """There are $n$ courses and $m$ rules "course $u$ must come before course $v$". Print an
order of all the courses that follows every rule. If there are several, print the
**lexicographically smallest** one (the smallest possible first course, then the smallest
possible second course, and so on). If no order works, print `IMPOSSIBLE`.

### Input
The first line has $n$ and $m$. Each of the next $m$ lines has $u$ and $v$.

### Output
One line with the order, or `IMPOSSIBLE`.

### Constraints
- $1 \\le n \\le 10^5$, $0 \\le m \\le 2 \\cdot 10^5$
""",
        ["5 3\n3 1\n3 2\n5 4\n", "3 3\n1 2\n2 3\n3 1\n"], small, large, _solve_topo,
        [("Kahn with a min-heap", "cpp", "AC", CPP_HEAD + "int main() {\n" + CPP_FAST + """    int n, m; cin >> n >> m; vector<vector<int>> adj(n + 1); vector<int> in(n + 1, 0);
    for (int i = 0; i < m; i++) { int u, v; cin >> u >> v; adj[u].push_back(v); in[v]++; }
    priority_queue<int, vector<int>, greater<int>> pq; for (int v = 1; v <= n; v++) if (!in[v]) pq.push(v);
    vector<int> out; while (!pq.empty()) { int v = pq.top(); pq.pop(); out.push_back(v); for (int u : adj[v]) if (--in[u] == 0) pq.push(u); }
    if ((int)out.size() < n) { cout << "IMPOSSIBLE\\n"; return 0; }
    for (int i = 0; i < n; i++) cout << out[i] << (i + 1 == n ? '\\n' : ' ');
}
"""),
         ("Kahn with heapq", "python", "AC", """import sys
import heapq

t = sys.stdin.buffer.read().split()
n, m = int(t[0]), int(t[1])
adj = [[] for _ in range(n + 1)]
indeg = [0] * (n + 1)
for k in range(m):
    u, v = int(t[2 + 2 * k]), int(t[3 + 2 * k])
    adj[u].append(v)
    indeg[v] += 1
pq = [v for v in range(1, n + 1) if indeg[v] == 0]
heapq.heapify(pq)
out = []
while pq:
    v = heapq.heappop(pq)
    out.append(v)
    for u in adj[v]:
        indeg[u] -= 1
        if indeg[u] == 0:
            heapq.heappush(pq, u)
print(' '.join(map(str, out)) if len(out) == n else 'IMPOSSIBLE')
"""),
         ("Plain queue (not the smallest order)", "cpp", "WA", CPP_HEAD + "int main() {\n" + CPP_FAST + """    int n, m; cin >> n >> m; vector<vector<int>> adj(n + 1); vector<int> in(n + 1, 0);
    for (int i = 0; i < m; i++) { int u, v; cin >> u >> v; adj[u].push_back(v); in[v]++; }
    queue<int> q; for (int v = 1; v <= n; v++) if (!in[v]) q.push(v);
    vector<int> out; while (!q.empty()) { int v = q.front(); q.pop(); out.push_back(v); for (int u : adj[v]) if (--in[u] == 0) q.push(u); }
    if ((int)out.size() < n) { cout << "IMPOSSIBLE\\n"; return 0; }
    for (int i = 0; i < n; i++) cout << out[i] << (i + 1 == n ? '\\n' : ' ');
}
""")])


PROBLEMS.append(_p_topo())

# ─── 12. Two Sum (function) ──────────────────────────────────────────────────

def _two_sum_case(n: int, r: random.Random) -> str:
    while True:
        nums = [r.randint(-10 ** 9, 10 ** 9) for _ in range(n)]
        i, j = sorted(r.sample(range(n), 2))
        target = nums[i] + nums[j]
        seen: Dict[int, int] = {}
        pairs = 0
        for x in nums:
            pairs += seen.get(target - x, 0)
            seen[x] = seen.get(x, 0) + 1
        if pairs == 1 and abs(target) <= 2 ** 31 - 1:
            return json.dumps(nums, separators=(",", ":")) + "\n" + str(target) + "\n"


def _solve_two_sum(s: str) -> str:
    lines = s.split("\n")
    nums, target = json.loads(lines[0]), int(lines[1])
    where: Dict[int, int] = {}
    for j, x in enumerate(nums):
        if target - x in where:
            return json.dumps([where[target - x], j])
        where.setdefault(x, j)
    raise ValueError("no pair")


def _p_two_sum() -> Problem:
    r = random.Random(12)
    small = [_two_sum_case(r.randint(2, 50), r) for _ in range(5)] + ["[3,3]\n6\n"]
    large = [_two_sum_case(100_000, r) for _ in range(3)]
    return Problem(
        "two-sum", "Two Sum", "easy", ["array", "hash map", "function"],
        """Given an array `nums` and a number `target`, return the indices $i < j$ of the two
numbers that add up to `target`, as `[i, j]` (counting from 0). Exactly one pair adds up to
`target`.

Write the method `twoSum` of `class Solution`: don't read input or print the answer.

### Constraints
- $2 \\le$ `nums.length` $\\le 10^5$
- $-10^9 \\le$ `nums[i]` $\\le 10^9$, and `target` fits in a 32-bit integer

### Example
`nums = [2,7,11,15]`, `target = 9` → `[0,1]`
""",
        ["[2,7,11,15]\n9\n", "[3,2,4]\n6\n"], small, large, _solve_two_sum,
        [("Hash map", "cpp", "AC", """class Solution {
public:
    vector<int> twoSum(vector<int>& nums, int target) {
        unordered_map<long long, int> where;
        for (int j = 0; j < (int)nums.size(); j++) {
            auto it = where.find((long long)target - nums[j]);
            if (it != where.end()) return {it->second, j};
            where.emplace(nums[j], j);
        }
        return {};
    }
};
"""),
         ("Hash map", "python", "AC", """class Solution:
    def twoSum(self, nums: List[int], target: int) -> List[int]:
        where = {}
        for j, x in enumerate(nums):
            if target - x in where:
                return [where[target - x], j]
            where.setdefault(x, j)
        return []
"""),
         ("Hash map", "java", "AC", """import java.util.*;

class Solution {
    public int[] twoSum(int[] nums, int target) {
        HashMap<Long, Integer> where = new HashMap<>();
        for (int j = 0; j < nums.length; j++) {
            Integer i = where.get((long) target - nums[j]);
            if (i != null) return new int[]{i, j};
            where.putIfAbsent((long) nums[j], j);
        }
        return new int[0];
    }
}
"""),
         ("Every pair", "python", "TLE", """class Solution:
    def twoSum(self, nums: List[int], target: int) -> List[int]:
        for i in range(len(nums)):
            for j in range(i + 1, len(nums)):
                if nums[i] + nums[j] == target:
                    return [i, j]
        return []
""")],
        kind="function",
        signature={"function": "twoSum", "params": [{"name": "nums", "type": "int[]"}, {"name": "target", "type": "int"}],
                   "returns": "int[]"})


PROBLEMS.append(_p_two_sum())

# ─── 13. Reverse a linked list (function) ────────────────────────────────────

def _p_reverse() -> Problem:
    r = random.Random(13)

    def case(n: int) -> str:
        return json.dumps([r.randint(-5000, 5000) for _ in range(n)], separators=(",", ":")) + "\n"
    small = [case(r.randint(0, 10)) for _ in range(5)] + ["[]\n", "[1]\n"]
    large = [case(5000), case(5000)]
    return Problem(
        "reverse-list", "Reverse a Linked List", "easy", ["linked list", "function"],
        """Reverse a singly linked list and return the new head.

Write the method `reverseList` of `class Solution`. `ListNode` is given.

### Constraints
- The list has between 0 and 5000 nodes.
- $-5000 \\le$ `Node.val` $\\le 5000$

### Example
`head = [1,2,3,4,5]` → `[5,4,3,2,1]`
""",
        ["[1,2,3,4,5]\n", "[1,2]\n"], small, large,
        lambda s: json.dumps(list(reversed(json.loads(s)))),
        [("Iterative", "cpp", "AC", """class Solution {
public:
    ListNode* reverseList(ListNode* head) {
        ListNode* prev = nullptr;
        while (head) { ListNode* next = head->next; head->next = prev; prev = head; head = next; }
        return prev;
    }
};
"""),
         ("Iterative", "python", "AC", """class Solution:
    def reverseList(self, head: Optional[ListNode]) -> Optional[ListNode]:
        prev = None
        while head:
            head.next, prev, head = prev, head, head.next
        return prev
"""),
         ("Iterative", "java", "AC", """class Solution {
    public ListNode reverseList(ListNode head) {
        ListNode prev = null;
        while (head != null) { ListNode next = head.next; head.next = prev; prev = head; head = next; }
        return prev;
    }
}
"""),
         ("Recursive (too deep for Python)", "python", "RE", """class Solution:
    def reverseList(self, head: Optional[ListNode]) -> Optional[ListNode]:
        if head is None or head.next is None:
            return head
        new_head = self.reverseList(head.next)
        head.next.next = head
        head.next = None
        return new_head
""")],
        kind="function",
        signature={"function": "reverseList", "params": [{"name": "head", "type": "ListNode"}], "returns": "ListNode"})


PROBLEMS.append(_p_reverse())

# ─── 14. Maximum depth of a binary tree (function) ───────────────────────────

def _tree_level_order(values: List[int], r: random.Random, skew: bool = False) -> Tuple[str, int]:
    """A binary search tree of `values` (inserted in order) in LeetCode's level-order form."""
    left: Dict[int, int] = {}
    right: Dict[int, int] = {}
    depth = {values[0]: 1} if values else {}
    for v in values[1:]:
        cur = values[0]
        while True:
            side = left if v < cur else right
            if cur in side:
                cur = side[cur]
            else:
                side[cur] = v
                depth[v] = depth[cur] + 1
                break
    out: List[Optional[int]] = []
    q = deque([values[0]] if values else [])
    while q:
        v = q.popleft()
        if v is None:
            out.append(None)
            continue
        out.append(v)
        q.append(left.get(v))
        q.append(right.get(v))
    while out and out[-1] is None:
        out.pop()
    return json.dumps(out, separators=(",", ":")), max(depth.values(), default=0)


def _p_depth() -> Problem:
    r = random.Random(14)
    cases: Dict[str, str] = {}

    def case(n: int, skew: bool = False) -> str:
        values = list(range(n)) if skew else r.sample(range(-10 ** 6, 10 ** 6), n)
        text, d = _tree_level_order(values, r, skew)
        cases[text] = str(d)
        return text + "\n"
    samples = ["[3,9,20,null,null,15,7]\n", "[1,null,2]\n"]
    cases["[3,9,20,null,null,15,7]"], cases["[1,null,2]"] = "3", "2"
    small = [case(r.randint(1, 15)) for _ in range(5)] + ["[]\n"]
    cases["[]"] = "0"
    large = [case(10_000), case(10_000), case(900, skew=True)]
    return Problem(
        "max-depth", "Maximum Depth of a Binary Tree", "easy", ["tree", "bfs", "dfs", "function"],
        """Return the maximum depth of a binary tree: the number of nodes on the longest path
from the root down to a leaf. An empty tree has depth 0.

Write the method `maxDepth` of `class Solution`. `TreeNode` is given; trees are written in
level order, with `null` for a missing child.

### Constraints
- The tree has between 0 and $10^4$ nodes.

### Example
`root = [3,9,20,null,null,15,7]` → `3`
""",
        samples, small, large, lambda s: cases[s.strip()],
        [("Recursive", "cpp", "AC", """class Solution {
public:
    int maxDepth(TreeNode* root) {
        return root ? 1 + max(maxDepth(root->left), maxDepth(root->right)) : 0;
    }
};
"""),
         ("Level by level", "python", "AC", """class Solution:
    def maxDepth(self, root: Optional[TreeNode]) -> int:
        depth, level = 0, [root] if root else []
        while level:
            depth += 1
            level = [c for n in level for c in (n.left, n.right) if c]
        return depth
"""),
         ("Recursive", "java", "AC", """class Solution {
    public int maxDepth(TreeNode root) {
        return root == null ? 0 : 1 + Math.max(maxDepth(root.left), maxDepth(root.right));
    }
}
"""),
         ("Counts edges, not nodes", "python", "WA", """class Solution:
    def maxDepth(self, root: Optional[TreeNode]) -> int:
        def edges(n):
            if n is None or (n.left is None and n.right is None):
                return 0
            return 1 + max(edges(n.left), edges(n.right))
        return edges(root)
""")],
        kind="function",
        signature={"function": "maxDepth", "params": [{"name": "root", "type": "TreeNode"}], "returns": "int"})


PROBLEMS.append(_p_depth())

# ─── 15. Employees earning more than their managers (SQL) ────────────────────

SQL_REF = ("SELECT e.name AS Employee FROM Employee e JOIN Employee m ON e.managerId = m.id\n"
           "WHERE e.salary > m.salary;\n")


def _sql_case(n: int, r: random.Random) -> str:
    names = [f"'{r.choice(['Asha', 'Ravi', 'Meera', 'Dev', 'Nia', 'Chen', 'Joe', 'Sam', 'Ana', 'Ivan'])}{i}'" for i in range(1, n + 1)]
    rows = []
    for i in range(1, n + 1):
        manager = "NULL" if i == 1 or r.random() < 0.1 else str(r.randint(1, i - 1))
        salary = r.choice([50_000, 60_000, 70_000, 80_000, 90_000])   # few values: many ties
        rows.append(f"({i}, {names[i - 1]}, {salary}, {manager})")
    return ("CREATE TABLE Employee (id INTEGER PRIMARY KEY, name TEXT, salary INTEGER, managerId INTEGER);\n"
            "INSERT INTO Employee VALUES\n" + ",\n".join(rows) + ";\n")


def _solve_sql(setup: str) -> str:
    db = sqlite3.connect(":memory:")
    db.executescript(setup)
    cur = db.execute(SQL_REF)
    return json.dumps({"columns": [d[0] for d in cur.description], "rows": [list(r) for r in cur.fetchall()]})


def _p_sql() -> Problem:
    r = random.Random(15)
    sample = ("CREATE TABLE Employee (id INTEGER PRIMARY KEY, name TEXT, salary INTEGER, managerId INTEGER);\n"
              "INSERT INTO Employee VALUES (1, 'Joe', 70000, 3), (2, 'Henry', 80000, 4), (3, 'Sam', 60000, NULL),\n"
              "  (4, 'Max', 90000, NULL), (5, 'Ana', 60000, 3);\n")
    return Problem(
        "sql-managers", "Employees Earning More Than Their Managers", "easy", ["sql", "join"],
        """The table `Employee(id, name, salary, managerId)` lists employees; `managerId` is the
`id` of their manager, or `NULL`. Write a query that returns one column, `Employee`, with
the name of every employee who earns **more** than their manager, in any order.

The database is SQLite.

### Example
With Joe (70000, manager Sam at 60000), Henry (80000, manager Max at 90000) and Ana (60000,
manager Sam), the result is `Joe`: Ana earns the same as Sam, not more.
""",
        [sample], [_sql_case(r.randint(3, 12), r) for _ in range(4)], [_sql_case(1000, r), _sql_case(1000, r)],
        _solve_sql,
        [("Self-join", "sql", "AC", SQL_REF),
         ("Earns at least as much (>=)", "sql", "WA", SQL_REF.replace(">", ">="))],
        kind="sql", checker={"kind": "sql_resultset", "options": {"ordered": False}})


PROBLEMS.append(_p_sql())


# ─── Packages ────────────────────────────────────────────────────────────────

def build_package(p: Problem) -> bytes:
    from backend.app.services.coding import packages
    from backend.app.services.coding.languages import registry

    files: Dict[str, bytes] = {"statement.md": p.statement.encode("utf-8")}
    groups = []
    n = 0
    for name, points, inputs in (("samples", 0, p.samples), ("small", 30, p.small), ("large", 70, p.large)):
        tests = []
        for inp in inputs:
            n += 1
            files[f"tests/{n:03d}.in"] = inp.encode("utf-8")
            files[f"tests/{n:03d}.ans"] = (p.solve(inp).strip() + "\n").encode("utf-8")
            tests.append({"name": f"{name}-{len(tests) + 1}", "input": f"tests/{n:03d}.in", "answer": f"tests/{n:03d}.ans"})
        groups.append({"name": name, "points": points, "scoring": "proportional", "is_sample": name == "samples",
                       "tests": tests})
    solutions = []
    for i, (name, lang, expected, source) in enumerate(p.solutions, 1):
        path = f"solutions/{i:02d}{registry.get(lang).extensions[0]}"
        files[path] = source.encode("utf-8")
        solutions.append({"name": name, "language": lang, "expected": expected, "is_main": i == 1, "file": path})
    meta = {"format": packages.FORMAT, "format_version": packages.FORMAT_VERSION, "title": p.title,
            "difficulty": p.difficulty, "tags": p.tags, "kind": p.kind, "time_limit_ms": p.time_limit_ms,
            "memory_mb": 256, "groups": groups, "solutions": solutions}
    if p.signature:
        meta["signature"] = p.signature
    if p.checker:
        meta["checker"] = p.checker
    files["problem.json"] = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    manifest = {"files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(name, data)
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return buf.getvalue()


def import_all(paths: List[Path], username: str) -> int:
    from backend.app.database import get_db, init_db
    from backend.app.services.auth import accounts
    from backend.app.services.coding import packages, queue, store, validation  # noqa: F401 - registers the job handlers

    init_db()
    user = accounts.find_user(username)
    if user is None or not user.is_staff:
        print(f"No teacher or admin called {username!r}. See: python -m backend.manage users")
        return 1
    existing = {q["title"] for q in store.list_problems(user)}
    failed = 0
    for path in paths:
        title = json.loads(zipfile.ZipFile(path).read("problem.json"))["title"]
        if title in existing:
            print(f"- {title}: already in the bank, skipped")
            continue
        p = packages.import_problem(path, user)
        # Queued here, not with validation.request(): that starts this process's own judge
        # workers, which must not run next to a Satyank that is already judging
        with get_db() as conn:
            queue.enqueue(conn, "validate", p["id"], queue.PRIORITY["validate"], user.id)
        print(f"- {title}: validating ...", flush=True)
        job = queue.latest_job("validate", p["id"])
        waited = 0
        while job and job["status"] in ("queued", "running"):
            if job["status"] == "queued" and waited >= 5 and not queue.service.running:
                # Satyank isn't running (its workers would have taken the job): judge here.
                # Never both: two worker 0s would share one sandbox folder.
                queue.service.start()
            time.sleep(1)
            waited += 1
            job = queue.latest_job("validate", p["id"])
        p = store.get_problem(p["id"])
        report = p.get("validation") or {}
        for c in report.get("checks", []):
            print(f"    {'ok  ' if c['ok'] else 'FAIL'} {c['name']}" + (f": {c['detail'][:200]}" if not c["ok"] and c["detail"] else ""))
        for s in report.get("solutions", []):
            print(f"         {s['name']} ({s['language']}): {s.get('verdict')}, slowest test {s.get('slowest_ms')} ms")
        for w in report.get("warnings", []):
            print(f"    note {w}")
        ready = store.is_ready(p)
        failed += not ready
        print(f"    {'ready' if ready else 'NOT ready: see Coding problems > Validate'}")
    queue.service.stop()
    return 1 if failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, help="folder for the problem packages (default: dsa-problems)")
    ap.add_argument("--import-as", metavar="USERNAME", help="import into this teacher's problem bank and validate")
    ap.add_argument("--only", nargs="*", metavar="KEY", help="only these problems: " + ", ".join(p.key for p in PROBLEMS))
    args = ap.parse_args(argv)
    chosen = [p for p in PROBLEMS if not args.only or p.key in args.only]
    out = args.out or Path("dsa-problems")
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, p in enumerate(chosen, 1):
        path = out / f"{i:02d}-{p.key}.zip"
        path.write_bytes(build_package(p))
        paths.append(path)
        print(f"{path}  ({path.stat().st_size // 1024} KB)")
    if args.import_as:
        return import_all(paths, args.import_as)
    print("Import them in Coding problems > Import problem, then Validate each one.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
