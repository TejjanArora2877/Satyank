"""Judge features in the real sandbox: groups, file I/O, custom checkers, isolation."""
import pytest

from backend.app.services.coding import judge as J

PY_SUM = b"a, b = map(int, input().split())\nprint(a + b)\n"
# Wrong only when the first number is 13
PY_UNLUCKY = b"a, b = map(int, input().split())\nprint(a + b + (a == 13))\n"


@pytest.fixture
def python(language):
    return language("python")


def test_selftest_passes(sandbox):
    from backend.app.services.coding.sandbox import selftest

    report = selftest.report()
    assert report.passed, report.summary()
    names = {c.name for c in report.checks}
    assert {"read Satyank's data", "read hidden tests", "connect to the internet",
            "connect to this computer (loopback)", "start another program", "memory limit"} <= names


def test_groups_skips_and_scores(python, make_tests):
    samples = make_tests([("1 1\n", "2\n")], group="samples")
    strict = make_tests([("2 2\n", "4\n"), ("13 1\n", "14\n"), ("3 3\n", "6\n")], group="strict")
    partial = make_tests([("4 4\n", "8\n"), ("13 2\n", "15\n")], group="partial")
    groups = [J.TestGroup("samples", 0), J.TestGroup("strict", 40, "all_or_nothing"), J.TestGroup("partial", 60)]
    j = J.judge(PY_UNLUCKY, "python", samples + strict + partial, groups=groups)
    assert [t.verdict for t in j.tests] == ["AC", "AC", "WA", "SK", "AC", "WA"]
    assert j.score == pytest.approx(30.0)
    assert j.max_score == 100
    assert j.verdict == "WA"
    full = J.judge(PY_SUM, "python", samples + strict + partial, groups=groups)
    assert full.verdict == "AC" and full.score == 100


def test_file_io_problem(python, make_tests):
    src = b"with open('input.txt') as f:\n    a, b = map(int, f.read().split())\nopen('output.txt', 'w').write(str(a * b))\n"
    limits = J.ProblemLimits(input_file="input.txt", output_file="output.txt")
    j = J.judge(src, "python", make_tests([("6 7\n", "42\n")]), limits=limits)
    assert j.verdict == "AC", [(t.verdict, t.message) for t in j.tests]
    j = J.judge(b"print(42)\n", "python", make_tests([("6 7\n", "42\n")]), limits=limits)
    assert j.verdict == "WA" and "output.txt" in j.tests[0].message


def test_output_file_cannot_be_a_link(python, make_tests, tmp_path):
    """The judge reads the output file outside the sandbox: a link made inside it must not
    point that read at a file of Satyank's. The secret holds the right answer, so following
    the link would be AC."""
    secret = tmp_path / "secret.txt"
    secret.write_text("42\n", encoding="utf-8")
    src = (f"import os\nsecret = {str(secret)!r}\n"
           "for make in (os.symlink, os.link):\n"
           "    try:\n        make(secret, 'output.txt')\n        break\n"
           "    except OSError:\n        pass\n").encode()
    limits = J.ProblemLimits(output_file="output.txt")
    j = J.judge(src, "python", make_tests([("", "42\n")]), limits=limits)
    assert j.verdict == "WA", [(t.verdict, t.message, t.stdout) for t in j.tests]
    assert "42" not in (j.tests[0].stdout or "")


def test_custom_checker_with_partial_credit(python, make_tests):
    # Any pair of numbers that adds up to the input is right; one right number is half right
    checker = J.CheckerSpec(kind="custom", language="python", source=(
        "import sys\n"
        "n = int(open(sys.argv[1]).read())\n"
        "out = open(sys.argv[2]).read().split()\n"
        "if len(out) == 2 and int(out[0]) + int(out[1]) == n:\n"
        "    print('ok', file=sys.stderr); sys.exit(0)\n"
        "if out and int(out[0]) <= n:\n"
        "    print('0.5 only the first number makes sense', file=sys.stderr); sys.exit(7)\n"
        "print('wrong answer', file=sys.stderr); sys.exit(1)\n"))
    tests = make_tests([("10\n", "anything\n")])
    good = J.judge(b"n = int(input())\nprint(3, n - 3)\n", "python", tests, checker=checker)
    assert good.verdict == "AC" and good.score == 100
    half = J.judge(b"print(4)\n", "python", tests, checker=checker)
    assert half.verdict == "WA" and half.score == 50 and "first number" in half.tests[0].message
    bad = J.judge(b"print(99, 1)\n", "python", tests, checker=checker)
    assert bad.verdict == "WA" and bad.score == 0


def test_run_with_own_input(python, make_tests):
    j = J.judge(b"print(input()[::-1])\n", "python", make_tests([("stressed\n", None)]))
    assert j.verdict == "OK"
    assert j.tests[0].stdout.strip() == "desserts"


def test_each_test_starts_in_an_empty_folder(python, make_tests):
    # Test 1 leaves a file behind; test 2 must not see it
    src = b"import os\nseen = os.path.exists('memo.txt')\nopen('memo.txt', 'w').write('x')\nprint('seen' if seen else 'fresh')\n"
    j = J.judge(src, "python", make_tests([("", "fresh\n"), ("", "fresh\n")]))
    assert [t.verdict for t in j.tests] == ["AC", "AC"]


def test_build_folder_is_read_only_during_tests(python, make_tests):
    src = (b"import sys, os\nme = os.path.abspath(sys.argv[0])\n"
           b"try:\n    open(me, 'a').write('# changed')\n    print('changed')\n"
           b"except OSError:\n    print('read-only')\n")
    j = J.judge(src, "python", make_tests([("", "read-only\n")]))
    assert j.verdict == "AC", j.tests[0].stdout


def test_compile_cache(language, make_tests):
    language("cpp")
    src = b"#include <cstdio>\nint main(){int a,b;std::scanf(\"%d%d\",&a,&b);std::printf(\"%d\\n\",a*b+7);}\n"
    tests = make_tests([("3 4\n", "19\n")])
    J.judge(src, "cpp", tests)
    again = J.judge(src, "cpp", tests)
    assert again.verdict == "AC" and again.compile_cached


def test_testlib_checker(language, make_tests):
    language("cpp")
    language("python")
    checker = J.CheckerSpec(kind="custom", language="cpp", source=(
        '#include "testlib.h"\n'
        "int main(int argc, char* argv[]) {\n"
        "    registerTestlibCmd(argc, argv);\n"
        "    long long n = inf.readLong();\n"
        "    long long a = ouf.readLong(), b = ouf.readLong();\n"
        '    if (a + b != n) quitf(_wa, "%lld + %lld is not %lld", a, b, n);\n'
        '    quitf(_ok, "%lld = %lld + %lld", n, a, b);\n'
        "}\n"))
    tests = make_tests([("10\n", "\n"), ("7\n", "\n")])
    good = J.judge(b"n = int(input())\nprint(1, n - 1)\n", "python", tests, checker=checker)
    assert good.verdict == "AC", [(t.verdict, t.message) for t in good.tests]
    bad = J.judge(b"n = int(input())\nprint(n, 1)\n", "python", tests, checker=checker)
    assert bad.verdict == "WA" and "is not 10" in bad.tests[0].message
