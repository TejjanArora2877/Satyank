"""Function (LeetCode-style) problems: signatures, test data checks, and the drivers in every
language: each type read and written back unchanged, in-place results, line numbers."""
import json

import pytest

from backend.app.services.coding import functions as F
from backend.app.services.coding import judge as J

LANGS = list(F.LANGUAGES)


# ─── Signatures and test data (no sandbox) ───────────────────────────────────

def test_signature_rules():
    sig = F.parse_signature({"function": "twoSum", "params": [{"name": "nums", "type": "int[]"},
                                                             {"name": "target", "type": "int"}], "returns": "int[]"})
    assert sig.result_type == "int[]" and sig.output is None
    void = F.parse_signature({"function": "rotate", "params": [{"name": "a", "type": "int[]"}],
                              "returns": "void", "output": "a"})
    assert void.result_type == "int[]"
    for bad in [
        {"function": "class", "params": [{"name": "a", "type": "int"}], "returns": "int"},
        {"function": "f", "params": [], "returns": "int"},
        {"function": "f", "params": [{"name": "a", "type": "int[][][]"}], "returns": "int"},
        {"function": "f", "params": [{"name": "a", "type": "int"}, {"name": "a", "type": "int"}], "returns": "int"},
        {"function": "f", "params": [{"name": "a", "type": "int"}], "returns": "void", "output": "a"},
        {"function": "f", "params": [{"name": "a", "type": "int[]"}], "returns": "void"},
        {"function": "f", "params": [{"name": "self", "type": "int"}], "returns": "int"},
        {"function": "f", "params": [{"name": "a", "type": "ListNode[]"}], "returns": "int"},
    ]:
        with pytest.raises(F.SignatureError):
            F.parse_signature(bad)


def test_input_checks():
    sig = F.parse_signature({"function": "f", "params": [{"name": "a", "type": "int[]"}, {"name": "c", "type": "char"},
                                                         {"name": "big", "type": "long"}, {"name": "t", "type": "TreeNode"}],
                             "returns": "int"})
    assert F.check_input('[1,2]\n"x"\n5\n[1,null,2]\n', sig, js=True) == []
    assert "Expected 4 line(s)" in F.check_input("[1]\n", sig, js=False)[0]
    assert F.check_input('[1,2.5]\n"x"\n5\n[1]\n', sig, js=False) == ["a[1]: expected a whole number, got 2.5"]
    assert "ASCII" in F.check_input('[1]\n"é"\n5\n[1]\n', sig, js=False)[0]
    assert "2^53" in F.check_input(f'[1]\n"x"\n{2 ** 60}\n[1]\n', sig, js=True)[0]
    assert F.check_input(f'[1]\n"x"\n{2 ** 60}\n[1]\n', sig, js=False) == []
    assert "root" in F.check_input('[1]\n"x"\n5\n[null,1]\n', sig, js=False)[0]
    assert "32-bit" in F.check_input(f'[{2 ** 31}]\n"x"\n5\n[1]\n', sig, js=False)[0]
    assert "not valid JSON" in F.check_input('[1]\n"x"\nNaN\n[1]\n', sig, js=False)[0]


def test_canonical_answers():
    tree = F.parse_signature({"function": "f", "params": [{"name": "t", "type": "TreeNode"}], "returns": "TreeNode"})
    assert F.canonical_answer(" [1, null, 2, null, null] ", tree) == "[1,null,2]\n"
    ints = F.parse_signature({"function": "f", "params": [{"name": "a", "type": "int"}], "returns": "int[]"})
    with pytest.raises(ValueError):
        F.canonical_answer('["a"]', ints)


def test_starter_code_mentions_every_parameter():
    sig = F.parse_signature({"function": "solve", "params": [{"name": "grid", "type": "int[][]"},
                                                             {"name": "head", "type": "ListNode"}], "returns": "string"})
    for lang in LANGS:
        code = F.starter(sig, lang)
        assert "solve" in code.lower() and "grid" in code and "head" in code   # C# writes Solve


# ─── Drivers (sandboxed) ─────────────────────────────────────────────────────

IDENTITY = {
    "python": "class Solution:\n    def echo(self, a, b):\n        return a\n",
    "java": "class Solution {\n    public {T} echo({T} a, int b) {\n        return a;\n    }\n}\n",
    "cpp": "class Solution {\npublic:\n    {T} echo({T} a, int b) {\n        return a;\n    }\n};\n",
    "javascript": "var echo = function(a, b) {\n    return a;\n};\n",
    "typescript": "function echo(a: any, b: number): any {\n    return a;\n}\n",
    "csharp": "public class Solution {\n    public {T} Echo({T} a, int b) {\n        return a;\n    }\n}\n",
    "kotlin": "class Solution {\n    fun echo(a: {T}, b: Int): {T} {\n        return a\n    }\n}\n",
}

# type -> inputs (each one test); the output must equal the input
ROUND_TRIPS = {
    "string[][]": [[["a", "é ü", "日本"], [], ["quote \" back \\ tab \t nl \n"]], [["😀", "\u0001"]]],
    "double[]": [[0.1, -2.5, 1e300, 5, 0, -1e-300]],
    "long[]": [[0, -1, 2 ** 53 - 1, -(2 ** 53 - 1)]],
    "bool[]": [[True, False, True], []],
    "char[]": [["a", " ", "\"", "\\", "z"]],
    "TreeNode": [[1, None, 2, 3], [], [5, 4, 8, 11, None, 13, 4, 7, 2, None, None, None, 1]],
    "ListNode": [[1, 2, 3, 4, 5], [], [-7]],
}


def _type_in(lang: str, t: str) -> str:
    if lang == "java":
        return F._java_type(t)
    if lang == "cpp":
        return F._cpp_type(t)
    if lang == "csharp":
        return F._cs_type(t)
    if lang == "kotlin":
        return F._kt_type(t)
    return ""


def _judge_function(lang, sig, code, cases, make_tests):
    tests = make_tests([("\n".join(json.dumps(v) for v in args) + "\n", F.canonical_answer(json.dumps(ans), sig))
                        for args, ans in cases])
    return J.judge(code.encode(), lang, tests, checker=J.CheckerSpec(kind="json_struct"),
                   program_builder=F.program_builder(sig))


@pytest.mark.parametrize("lang", LANGS)
def test_every_type_reads_and_writes_back(lang, language, make_tests):
    language(lang)
    for t, values in ROUND_TRIPS.items():
        sig = F.parse_signature({"function": "echo", "params": [{"name": "a", "type": t}, {"name": "b", "type": "int"}],
                                 "returns": t})
        code = IDENTITY[lang].replace("{T}", _type_in(lang, t))
        result = _judge_function(lang, sig, code, [((v, 7), v) for v in values], make_tests)
        assert result.verdict == "AC", (t, result.compile_output, [(x.verdict, x.message, x.stderr) for x in result.tests])


IN_PLACE = {
    "python": "class Solution:\n    def rev(self, s):\n        s.reverse()\n",
    "java": "class Solution {\n    public void rev(char[] s) {\n        for (int i = 0, j = s.length - 1; i < j; i++, j--) { char t = s[i]; s[i] = s[j]; s[j] = t; }\n    }\n}\n",
    "cpp": "class Solution {\npublic:\n    void rev(vector<char>& s) {\n        reverse(s.begin(), s.end());\n    }\n};\n",
    "javascript": "var rev = function(s) {\n    s.reverse();\n};\n",
    "typescript": "function rev(s: string[]): void {\n    s.reverse();\n}\n",
    "csharp": "public class Solution {\n    public void Rev(char[] s) {\n        System.Array.Reverse(s);\n    }\n}\n",
    "kotlin": "class Solution {\n    fun rev(s: CharArray) {\n        s.reverse()\n    }\n}\n",
}

TWO_SUM = {
    "python": "class Solution:\n    def twoSum(self, nums: List[int], target: int) -> List[int]:\n"
              "        seen = {}\n        for i, x in enumerate(nums):\n"
              "            if target - x in seen:\n                return [seen[target - x], i]\n            seen[x] = i\n",
    "java": "import java.util.*;\nclass Solution {\n    public int[] twoSum(int[] nums, int target) {\n"
            "        Map<Integer, Integer> seen = new HashMap<>();\n"
            "        for (int i = 0; i < nums.length; i++) {\n"
            "            if (seen.containsKey(target - nums[i])) return new int[]{seen.get(target - nums[i]), i};\n"
            "            seen.put(nums[i], i);\n        }\n        return new int[0];\n    }\n}\n",
    "cpp": "class Solution {\npublic:\n    vector<int> twoSum(vector<int>& nums, int target) {\n"
           "        unordered_map<int, int> seen;\n        for (int i = 0; i < (int)nums.size(); i++) {\n"
           "            if (seen.count(target - nums[i])) return {seen[target - nums[i]], i};\n"
           "            seen[nums[i]] = i;\n        }\n        return {};\n    }\n};\n",
    "javascript": "var twoSum = function(nums, target) {\n    const seen = new Map();\n"
                  "    for (let i = 0; i < nums.length; i++) {\n"
                  "        if (seen.has(target - nums[i])) return [seen.get(target - nums[i]), i];\n"
                  "        seen.set(nums[i], i);\n    }\n};\n",
    "typescript": "function twoSum(nums: number[], target: number): number[] {\n    const seen = new Map<number, number>();\n"
                  "    for (let i = 0; i < nums.length; i++) {\n"
                  "        if (seen.has(target - nums[i])) return [seen.get(target - nums[i])!, i];\n"
                  "        seen.set(nums[i], i);\n    }\n    return [];\n}\n",
    "csharp": "using System.Collections.Generic;\npublic class Solution {\n    public int[] TwoSum(int[] nums, int target) {\n"
              "        var seen = new Dictionary<int, int>();\n        for (int i = 0; i < nums.Length; i++) {\n"
              "            if (seen.TryGetValue(target - nums[i], out int j)) return new[] { j, i };\n"
              "            seen[nums[i]] = i;\n        }\n        return new int[0];\n    }\n}\n",
    "kotlin": "class Solution {\n    fun twoSum(nums: IntArray, target: Int): IntArray {\n        val seen = HashMap<Int, Int>()\n"
              "        for (i in nums.indices) {\n            seen[target - nums[i]]?.let { return intArrayOf(it, i) }\n"
              "            seen[nums[i]] = i\n        }\n        return intArrayOf()\n    }\n}\n",
}

WRONG = {
    "python": "class Solution:\n    def twoSum(self, nums, target):\n        return [0, 0]\n",
    "java": "class Solution {\n    public int[] twoSum(int[] nums, int target) { return new int[]{0, 0}; }\n}\n",
    "cpp": "class Solution {\npublic:\n    vector<int> twoSum(vector<int>& nums, int target) { return {0, 0}; }\n};\n",
    "javascript": "var twoSum = function(nums, target) { return [0, 0]; };\n",
    "typescript": "function twoSum(nums: number[], target: number): number[] { return [0, 0]; }\n",
    "csharp": "public class Solution {\n    public int[] TwoSum(int[] nums, int target) { return new[] { 0, 0 }; }\n}\n",
    "kotlin": "class Solution {\n    fun twoSum(nums: IntArray, target: Int): IntArray = intArrayOf(0, 0)\n}\n",
}

# A runtime error on line 3 of the student's code
CRASH_LINE_3 = {
    "python": "class Solution:\n    def twoSum(self, nums, target):\n        return nums[100]\n",
    "javascript": "var twoSum = function(nums, target) {\n    const x = null;\n    return x.length;\n};\n",
}
# A compile error on line 3
COMPILE_LINE_3 = {
    "java": "class Solution {\n    public int[] twoSum(int[] nums, int target) {\n        return nope;\n    }\n}\n",
    "cpp": "class Solution {\npublic:\n    vector<int> twoSum(vector<int>& nums, int target) { return nope; }\n};\n",
    "typescript": "function twoSum(nums: number[], target: number): number[] {\n    const n: number = 1;\n    return nope;\n}\n",
    "csharp": "public class Solution {\n    public int[] TwoSum(int[] nums, int target) {\n        return nope;\n    }\n}\n",
    "kotlin": "class Solution {\n    fun twoSum(nums: IntArray, target: Int): IntArray {\n        return nope\n    }\n}\n",
}


@pytest.mark.parametrize("lang", LANGS)
def test_in_place_two_sum_and_line_numbers(lang, language, make_tests):
    language(lang)
    rev = F.parse_signature({"function": "rev", "params": [{"name": "s", "type": "char[]"}], "returns": "void", "output": "s"})
    r = _judge_function(lang, rev, IN_PLACE[lang], [((["h", "e", "y"],), ["y", "e", "h"])], make_tests)
    assert r.verdict == "AC", (r.compile_output, [(x.verdict, x.message, x.stderr) for x in r.tests])

    two = F.parse_signature({"function": "twoSum", "params": [{"name": "nums", "type": "int[]"},
                                                             {"name": "target", "type": "int"}], "returns": "int[]"})
    cases = [(([2, 7, 11, 15], 9), [0, 1]), (([3, 2, 4], 6), [1, 2]), (([3, 3], 6), [0, 1])]
    r = _judge_function(lang, two, TWO_SUM[lang], cases, make_tests)
    assert r.verdict == "AC", (r.compile_output, [(x.verdict, x.message, x.stderr) for x in r.tests])

    r = _judge_function(lang, two, WRONG[lang], cases, make_tests)
    assert r.verdict == "WA"

    if lang in CRASH_LINE_3:
        r = _judge_function(lang, two, CRASH_LINE_3[lang], cases[:1], make_tests)
        assert r.verdict == "RE"
        marker = 'solution.py", line 3' if lang == "python" else "solution.js:3"
        assert marker in r.tests[0].stderr, r.tests[0].stderr
    if lang in COMPILE_LINE_3:
        r = _judge_function(lang, two, COMPILE_LINE_3[lang], cases[:1], make_tests)
        assert r.verdict == "CE"
        marker = {"java": "Solution.java:3", "cpp": "solution.cpp:3", "typescript": "main.ts(3,",
                  "csharp": "Solution.cs(3,", "kotlin": "Solution.kt:3"}[lang]
        assert marker in r.compile_output, r.compile_output


def test_wrong_return_type_is_a_runtime_error(language, make_tests):
    language("python")
    sig = F.parse_signature({"function": "f", "params": [{"name": "a", "type": "int"}], "returns": "int[]"})
    code = "class Solution:\n    def f(self, a):\n        return 'nope'\n"
    r = _judge_function("python", sig, code, [((1,), [1])], make_tests)
    assert r.verdict == "RE" and "expected a list" in r.tests[0].message


def test_student_output_stays_visible(language, make_tests):
    language("python")
    sig = F.parse_signature({"function": "f", "params": [{"name": "a", "type": "int"}], "returns": "int"})
    code = "class Solution:\n    def f(self, a):\n        print('debugging', a)\n        return a * 2\n"
    r = _judge_function("python", sig, code, [((21,), 42)], make_tests)
    assert r.verdict == "AC" and "debugging 21" in r.tests[0].stdout


def test_sql_problem(language, make_tests):
    language("python")
    setup = ("CREATE TABLE emp(id INTEGER, name TEXT, dept TEXT, salary REAL);\n"
             "INSERT INTO emp VALUES (1,'Asha','eng',100.5),(2,'Ben','eng',90),(3,'Chen','ops',70);\n")
    expected = json.dumps({"columns": ["dept", "total"], "rows": [["eng", 190.5], ["ops", 70.0]]})
    tests = make_tests([(setup, expected)])
    good = b"-- totals by department\nSELECT dept, SUM(salary) AS total\nFROM emp GROUP BY dept;\n"
    r = J.judge(good, "sql", tests, checker=J.CheckerSpec(kind="sql_resultset"))
    assert r.verdict == "AC", [(t.verdict, t.message, t.stderr) for t in r.tests]
    reordered = b"SELECT dept, SUM(salary) FROM emp GROUP BY dept ORDER BY dept DESC;"
    assert J.judge(reordered, "sql", tests, checker=J.CheckerSpec(kind="sql_resultset")).verdict == "AC"
    ordered = J.CheckerSpec(kind="sql_resultset", options={"ordered": True})
    assert J.judge(reordered, "sql", tests, checker=ordered).verdict == "WA"
    bad = J.judge(b"SELECT nope FROM emp;", "sql", tests, checker=J.CheckerSpec(kind="sql_resultset"))
    assert bad.verdict == "RE" and "no such column" in bad.tests[0].message
    attach = J.judge(b"ATTACH DATABASE 'x.db' AS x; SELECT 1;", "sql", tests, checker=J.CheckerSpec(kind="sql_resultset"))
    assert attach.verdict == "RE" and "not authorized" in attach.tests[0].message
