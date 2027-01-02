"""
Every language, in the real sandbox: the same programs must get the same verdicts on
Windows, Linux and macOS. A Tier 2 language is offered on an OS only where this passes.
"""
from dataclasses import replace

import pytest

from backend.app.services.coding import judge as J
from backend.app.services.coding import starters

from . import tier2_programs as T2
from .conftest import TIER1, TIER2

LANGS = TIER1 + TIER2

# Sum all integers on stdin
SUM = {
    "c": '#include <stdio.h>\nint main(void){long long s=0,x;while(scanf("%lld",&x)==1)s+=x;printf("%lld\\n",s);return 0;}\n',
    "cpp": "#include <bits/stdc++.h>\nint main(){std::ios::sync_with_stdio(false);std::cin.tie(nullptr);"
           "long long s=0,x;while(std::cin>>x)s+=x;std::cout<<s<<'\\n';}\n",
    "java": "import java.io.*;\npublic class Main{public static void main(String[] a)throws IOException{"
            "BufferedReader r=new BufferedReader(new InputStreamReader(System.in));long s=0;String l;"
            "while((l=r.readLine())!=null){for(String t:l.trim().split(\"\\\\s+\"))if(!t.isEmpty())s+=Long.parseLong(t);}"
            "System.out.println(s);}}\n",
    "python": "import sys\nprint(sum(map(int, sys.stdin.buffer.read().split())))\n",
    "javascript": 'const d=require("fs").readFileSync(0,"utf8").split(/\\s+/).filter(Boolean);'
                  "let s=0n;for(const t of d)s+=BigInt(t);console.log(s.toString());\n",
    "typescript": 'import * as fs from "fs";\nconst d: string[] = fs.readFileSync(0, "utf8").split(/\\s+/).filter(Boolean);\n'
                  "let s: bigint = 0n;\nfor (const t of d) s += BigInt(t);\nconsole.log(s.toString());\n",
}

# Print the first line of input back
ECHO = {
    "c": '#include <stdio.h>\nint main(void){char b[4096];if(fgets(b,sizeof b,stdin))fputs(b,stdout);return 0;}\n',
    "cpp": "#include <iostream>\n#include <string>\nint main(){std::string s;std::getline(std::cin,s);std::cout<<s<<\"\\n\";}\n",
    "java": "import java.io.*;\nimport java.nio.charset.StandardCharsets;\npublic class Main{public static void main(String[] a)throws IOException{"
            "BufferedReader r=new BufferedReader(new InputStreamReader(System.in,StandardCharsets.UTF_8));"
            "System.out.println(r.readLine());}}\n",
    "python": "print(input())\n",
    "javascript": 'console.log(require("fs").readFileSync(0,"utf8").split("\\n")[0]);\n',
    "typescript": 'import * as fs from "fs";\nconsole.log(fs.readFileSync(0, "utf8").split("\\n")[0]);\n',
}

EXIT3 = {
    "c": "int main(void){return 3;}\n",
    "cpp": "int main(){return 3;}\n",
    "java": "public class Main{public static void main(String[] a){System.exit(3);}}\n",
    "python": "import sys\nsys.exit(3)\n",
    "javascript": "process.exit(3);\n",
    "typescript": "process.exit(3);\n",
}

# A compile or syntax error on line 3
CE_LINE3 = {
    "c": "#include <stdio.h>\nint main(void){\n  return undefined_name;\n}\n",
    "cpp": "#include <cstdio>\nint main(){\n  return undefined_name;\n}\n",
    "java": "public class Main{\n  public static void main(String[] a){\n    int x = ;\n  }\n}\n",
    "python": "x = 1\ny = 2\nif x == :\n    pass\n",
    "javascript": "let a = 1;\nlet b = 2;\nlet c = );\n",
    "typescript": "let a: number = 1;\nlet b: number = 2;\nlet c: number = \"three\";\n",
}
CE_MARKER = {"c": "main.c:3", "cpp": "main.cpp:3", "java": "Main.java:3", "python": "line 3",
             "javascript": "main.js:3", "typescript": "main.ts(3,"}

BUSY = {
    "c": "int main(void){volatile unsigned long long i=0;for(;;)i++;}\n",
    "cpp": "int main(){volatile unsigned long long i=0;for(;;)i++;}\n",
    "java": "public class Main{static volatile long i;public static void main(String[] a){for(;;)i++;}}\n",
    "python": "while True:\n    pass\n",
    "javascript": "let i=0;for(;;)i++;\n",
    "typescript": "let i: number = 0;\nfor (;;) i++;\n",
}

# Grow memory in 8 MB steps, touching it, far past a 256 MB limit
ALLOC = {
    # The pointers are kept where the compiler can't see them unused: Apple clang removes a
    # malloc and memset nobody reads
    "c": "#include <stdlib.h>\n#include <string.h>\nchar *volatile keep[128];\nint main(void){for(int i=0;i<128;i++){"
         "char*p=malloc(8<<20);if(!p)return 1;memset(p,1,8<<20);keep[i]=p;}return 0;}\n",
    "cpp": "#include <vector>\n#include <cstring>\nint main(){std::vector<char*> v;for(int i=0;i<128;i++){"
           "char*p=new char[8<<20];std::memset(p,1,8<<20);v.push_back(p);}return 0;}\n",
    "java": "import java.util.*;\npublic class Main{public static void main(String[] a){List<long[]> l=new ArrayList<>();"
            "for(int i=0;i<128;i++){long[] x=new long[1<<20];Arrays.fill(x,1);l.add(x);}}}\n",
    "python": "chunks = [bytearray(b'x' * (8 << 20)) for _ in range(128)]\n",
    "javascript": "const a=[];for(let i=0;i<128;i++){a.push(new Float64Array(1<<20).fill(1));}\n",
    "typescript": "const a: Float64Array[] = [];\nfor (let i = 0; i < 128; i++) a.push(new Float64Array(1 << 20).fill(1));\n",
}

FLOOD = {
    "c": '#include <stdio.h>\nint main(void){for(;;)puts("spam spam spam spam spam spam spam spam");}\n',
    "cpp": '#include <cstdio>\nint main(){for(;;)std::puts("spam spam spam spam spam spam spam spam");}\n',
    "java": 'public class Main{public static void main(String[] a){StringBuilder b=new StringBuilder();'
            'for(int i=0;i<1000;i++)b.append("spam spam spam spam\\n");String s=b.toString();for(;;)System.out.print(s);}}\n',
    "python": "import sys\nline = 'spam ' * 200 + '\\n'\nwhile True:\n    sys.stdout.write(line)\n",
    "javascript": 'const s="spam ".repeat(2000)+"\\n";for(;;)process.stdout.write(s);\n',
    "typescript": 'const s: string = "spam ".repeat(2000) + "\\n";\nfor (;;) process.stdout.write(s);\n',
}

for _table, _extra in ((SUM, T2.SUM), (ECHO, T2.ECHO), (EXIT3, T2.EXIT3), (CE_LINE3, T2.CE_LINE3),
                       (CE_MARKER, T2.CE_MARKER), (BUSY, T2.BUSY), (ALLOC, T2.ALLOC), (FLOOD, T2.FLOOD)):
    _table.update(_extra)

FAST = J.ProblemLimits(time_limit_ms=1000, memory_mb=256, output_limit_mb=1,
                       time_factors={lang: 1.0 for lang in LANGS})
# Filling the memory takes CPU time too: on a slow machine Bash and C# need over a second to
# reach 256 MB, and would get TLE first. Only the memory limit should be able to stop them.
ROOMY = replace(FAST, time_limit_ms=10_000)


@pytest.fixture(params=LANGS)
def lang(request, language):
    return language(request.param).id


def test_accepts_correct_answers(lang, make_tests):
    tests = make_tests([("1 2\n", "3\n"), ("-5 5\n", "0\n"), ("1000000000000 1000000000000\n", "2000000000000\n")])
    j = J.judge(SUM[lang].encode(), lang, tests)
    assert j.verdict == "AC", (j.compile_output, [(t.verdict, t.message) for t in j.tests])
    assert j.score == 100
    assert j.toolchain and j.sandbox and j.limits["time_ms"] > 0


def test_large_input(lang, make_tests):
    if lang == "bash":
        pytest.skip("Bash reads a million lines far too slowly for any time limit: that is the language, not the judge.")
    numbers = "\n".join(str(i) for i in range(1, 1_000_001)) + "\n"   # ~6.9 MB
    tests = make_tests([(numbers, f"{1_000_000 * 1_000_001 // 2}\n")])
    j = J.judge(SUM[lang].encode(), lang, tests)
    assert j.verdict == "AC", [(t.verdict, t.message, t.cpu_ms) for t in j.tests]


def test_unicode_round_trip(lang, make_tests):
    text = "héllo wörld ✓ 你好 🙂"
    j = J.judge(ECHO[lang].encode(), lang, make_tests([(text + "\n", text + "\n")]),
                checker=J.CheckerSpec("exact"))
    assert j.verdict == "AC", [(t.verdict, t.message, t.stdout) for t in j.tests]


def test_exit_code_is_a_runtime_error(lang, make_tests):
    j = J.judge(EXIT3[lang].encode(), lang, make_tests([("", "")]))
    assert j.verdict == "RE"
    assert j.tests[0].exit_code == 3


def test_compile_error_points_at_the_line(lang, make_tests):
    if lang not in CE_LINE3:
        pytest.skip("R has no syntax check before it runs: a syntax error is a runtime error.")
    j = J.judge(CE_LINE3[lang].encode(), lang, make_tests([("", "")]))
    assert j.verdict == "CE"
    assert CE_MARKER[lang] in j.compile_output, j.compile_output
    assert "runtimes" not in j.compile_output.lower() and "\\runs\\" not in j.compile_output


def test_time_limit(lang, make_tests):
    j = J.judge(BUSY[lang].encode(), lang, make_tests([("", "")]), limits=FAST)
    assert j.verdict == "TLE"
    assert j.tests[0].cpu_ms >= j.limits["time_ms"]


def test_memory_limit(lang, make_tests):
    j = J.judge(ALLOC[lang].encode(), lang, make_tests([("", "")]), limits=ROOMY)
    assert j.verdict == "MLE", [(t.verdict, t.message, t.memory_kb, t.stderr[-200:]) for t in j.tests]


def test_output_limit(lang, make_tests):
    j = J.judge(FLOOD[lang].encode(), lang, make_tests([("", "")]), limits=FAST)
    assert j.verdict == "OLE"


def test_same_verdict_every_time(lang, make_tests):
    tests = make_tests([("2 2\n", "4\n"), ("2 2\n", "5\n")])
    runs = [J.judge(SUM[lang].encode(), lang, tests) for _ in range(3)]
    assert {r.verdict for r in runs} == {"WA"}
    assert len({tuple((t.verdict, t.stdout) for t in r.tests) for r in runs}) == 1


def test_the_starter_compiles(lang, make_tests):
    """The template a student starts from must build, and run on a small input."""
    j = J.judge(starters.STDIO_TEMPLATES[lang].encode(), lang, make_tests([("1\n", "")]))
    assert j.verdict not in ("CE", "IE"), (j.compile_output, [(t.verdict, t.message) for t in j.tests])


@pytest.mark.parametrize("tier2", TIER2)
def test_standard_library_loads(tier2, language, make_tests):
    """A program that imports from the standard library: its files must load in the sandbox."""
    lang = language(tier2).id
    j = J.judge(T2.STDLIB[lang].encode(), lang, make_tests([("1 2\n", "3\n")]))
    assert j.verdict == "AC", (j.compile_output, [(t.verdict, t.message, t.stderr[-300:]) for t in j.tests])


def test_a_fork_bomb_is_contained(language, make_tests):
    """Bash may run other programs, but only a few at once: a fork bomb must end inside the
    sandbox and its limits, never as a judge failure. Any verdict will do: once forks are
    refused the shell may give up and finish normally, with no output (AC on an empty test)."""
    lang = language("bash").id
    bomb = "f() { f | f & }\nf\nwait\n"
    j = J.judge(bomb.encode(), lang, make_tests([("", "")]), limits=FAST)
    assert j.verdict in ("AC", "RE", "TLE", "WA", "MLE", "OLE"), (j.verdict, [(t.verdict, t.message) for t in j.tests])
    # and the judge still works afterwards
    ok = J.judge(SUM[lang].encode(), lang, make_tests([("1 2\n", "3\n")]))
    assert ok.verdict == "AC"
