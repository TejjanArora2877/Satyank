"""
The conformance programs (see test_language_conformance.py) in each Tier 2 language.
"""

SUM = {
    "csharp": "using System;\nclass P{static void Main(){long s=0;foreach(var t in Console.In.ReadToEnd()"
              ".Split((char[])null,StringSplitOptions.RemoveEmptyEntries))s+=long.Parse(t);Console.WriteLine(s);}}\n",
    "go": 'package main\n\nimport (\n\t"bufio"\n\t"fmt"\n\t"os"\n)\n\nfunc main() {\n\tr := bufio.NewReaderSize(os.Stdin, 1<<20)\n'
          "\tvar s, x int64\n\tfor {\n\t\tif _, err := fmt.Fscan(r, &x); err != nil {\n\t\t\tbreak\n\t\t}\n\t\ts += x\n\t}\n"
          "\tfmt.Println(s)\n}\n",
    "rust": "use std::io::Read;\nfn main(){let mut s=String::new();std::io::stdin().read_to_string(&mut s).unwrap();"
            'let t:i64=s.split_ascii_whitespace().map(|x|x.parse::<i64>().unwrap()).sum();println!("{}",t);}\n',
    "kotlin": "fun main() {\n    val t = System.`in`.bufferedReader().readText().split(Regex(\"\\\\s+\")).filter { it.isNotEmpty() }\n"
              "    var s = 0L\n    for (x in t) s += x.toLong()\n    println(s)\n}\n",
    "php": "<?php\n$s = 0;\nforeach (preg_split('/\\s+/', trim(stream_get_contents(STDIN))) as $x) if ($x !== '') $s += intval($x);\n"
           'echo $s, "\\n";\n',
    "ruby": "puts $stdin.read.split.sum(&:to_i)\n",
    "r": 'x <- scan(file("stdin"), what = double(), quiet = TRUE)\ncat(format(sum(x), scientific = FALSE), "\\n", sep = "")\n',
    "bash": 's=0\nwhile read -r line; do for x in $line; do s=$((s + x)); done; done\necho "$s"\n',
}

ECHO = {
    "csharp": "using System;\nclass P{static void Main(){Console.WriteLine(Console.ReadLine());}}\n",
    "go": 'package main\n\nimport (\n\t"bufio"\n\t"fmt"\n\t"os"\n)\n\nfunc main() {\n'
          "\tl, _ := bufio.NewReader(os.Stdin).ReadString('\\n')\n\tfmt.Print(l)\n}\n",
    "rust": 'fn main(){let mut l=String::new();std::io::stdin().read_line(&mut l).unwrap();print!("{}",l);}\n',
    "kotlin": "fun main() {\n    println(readLine())\n}\n",
    "php": "<?php\necho fgets(STDIN);\n",
    "ruby": "puts $stdin.gets\n",
    "r": 'cat(readLines(file("stdin"), n = 1), "\\n", sep = "")\n',
    "bash": "read -r l\nprintf '%s\\n' \"$l\"\n",
}

EXIT3 = {
    "csharp": "class P{static int Main(){return 3;}}\n",
    "go": 'package main\n\nimport "os"\n\nfunc main() { os.Exit(3) }\n',
    "rust": "fn main(){std::process::exit(3);}\n",
    "kotlin": "import kotlin.system.exitProcess\n\nfun main() {\n    exitProcess(3)\n}\n",
    "php": "<?php\nexit(3);\n",
    "ruby": "exit 3\n",
    "r": "quit(status = 3)\n",
    "bash": "exit 3\n",
}

# A compile or syntax error on line 3 (R has no check before it runs)
CE_LINE3 = {
    "csharp": "class P{\n  static void Main(){\n    int x = undefined_name;\n  }\n}\n",
    "go": "package main\n\nvar x = undefined_name\n\nfunc main() {}\n",
    "rust": "fn main() {\n    let a = 1;\n    let b = undefined_name;\n}\n",
    "kotlin": 'fun main() {\n    val a = 1\n    val b: Int = "x"\n}\n',
    "php": "<?php\n$a = 1;\n$b = ;\n",
    "ruby": "a = 1\nb = 2\nc = )\n",
    "bash": "x=1\ny=2\nif then\n",
}
CE_MARKER = {"csharp": "main.cs(3,", "go": "main.go:3", "rust": "main.rs:3", "kotlin": "main.kt:3",
             "php": "on line 3", "ruby": "main.rb:3", "bash": "line 3"}

BUSY = {
    "csharp": "class P{static void Main(){long i=0;for(;;)i++;}}\n",
    "go": "package main\n\nfunc main() {\n\tfor {\n\t}\n}\n",
    "rust": "fn main(){let mut i:u64=0;loop{i=std::hint::black_box(i+1);}}\n",
    "kotlin": "fun main() {\n    var i = 0L\n    while (true) i++\n}\n",
    "php": "<?php\nwhile (true) {}\n",
    "ruby": "loop {}\n",
    "r": "repeat {}\n",
    "bash": "while :; do :; done\n",
}

# Grow memory in 8 MB steps, touching it, far past a 256 MB limit
ALLOC = {
    "csharp": "using System.Collections.Generic;\nclass P{static void Main(){var l=new List<byte[]>();for(int i=0;i<128;i++)"
              "{var b=new byte[8<<20];for(int j=0;j<b.Length;j+=4096)b[j]=1;l.Add(b);}System.GC.KeepAlive(l);}}\n",
    "go": "package main\n\nvar keep [][]byte\n\nfunc main() {\n\tfor i := 0; i < 128; i++ {\n\t\tb := make([]byte, 8<<20)\n"
          "\t\tfor j := range b {\n\t\t\tb[j] = 1\n\t\t}\n\t\tkeep = append(keep, b)\n\t}\n}\n",
    "rust": "fn main(){let mut v:Vec<Vec<u8>>=Vec::new();for _ in 0..128{v.push(vec![1u8;8<<20]);}std::hint::black_box(&v);}\n",
    "kotlin": "fun main() {\n    val l = ArrayList<LongArray>()\n    repeat(128) { val x = LongArray(1 shl 20); x.fill(1); l.add(x) }\n}\n",
    "php": "<?php\n$a = [];\nfor ($i = 0; $i < 128; $i++) $a[] = str_repeat(chr(65 + $i % 26), 8 << 20);\n",
    "ruby": "a = []\n128.times { |i| a << ((65 + i % 26).chr * (8 << 20)) }\n",
    "r": "x <- list()\nfor (i in 1:128) x[[i]] <- rep(i, 2^20)\n",
    "bash": 's=x\nfor i in $(seq 1 29); do s="$s$s"; done\necho ${#s}\n',
}

FLOOD = {
    "csharp": "class P{static void Main(){var s=new string('x',100)+\"\\n\";for(;;)System.Console.Write(s);}}\n",
    "go": 'package main\n\nimport (\n\t"bufio"\n\t"os"\n)\n\nfunc main() {\n\tw := bufio.NewWriter(os.Stdout)\n\tfor {\n'
          '\t\tif _, err := w.WriteString("spam spam spam spam spam\\n"); err != nil {\n\t\t\treturn\n\t\t}\n\t}\n}\n',
    "rust": "use std::io::Write;\nfn main(){let o=std::io::stdout();let mut w=std::io::BufWriter::new(o.lock());"
            'loop{if w.write_all(b"spam spam spam spam\\n").is_err(){break}}}\n',
    "kotlin": 'fun main() {\n    val s = "spam ".repeat(2000) + "\\n"\n    while (true) print(s)\n}\n',
    "php": '<?php\n$s = str_repeat("spam ", 2000) . "\\n";\nwhile (true) echo $s;\n',
    "ruby": 's = "spam " * 2000 + "\\n"\nloop { $stdout.write(s) }\n',
    "r": 's <- paste(rep("spam", 2000), collapse = " ")\nrepeat cat(s, "\\n")\n',
    "bash": "s=$(printf 'spam %.0s' {1..2000})\nwhile :; do echo \"$s\"; done\n",
}

# Uses the standard library (a JSON or collections module): its files must load in the sandbox.
# Prints 3 for the input "1 2".
STDLIB = {
    "csharp": "using System;\nusing System.Text.Json;\nusing System.Linq;\nclass P{static void Main(){"
              "var a=JsonSerializer.Deserialize<int[]>(\"[\"+string.Join(\",\",Console.In.ReadToEnd().Split((char[])null,"
              "StringSplitOptions.RemoveEmptyEntries))+\"]\");Console.WriteLine(a.Sum());}}\n",
    "go": 'package main\n\nimport (\n\t"encoding/json"\n\t"fmt"\n\t"sort"\n\t"strings"\n)\n\nfunc main() {\n'
          '\tvar a, b int\n\tfmt.Scan(&a, &b)\n\tvar v []int\n\tjson.NewDecoder(strings.NewReader(fmt.Sprintf("[%d,%d]", a, b))).Decode(&v)\n'
          "\tsort.Ints(v)\n\tfmt.Println(v[0] + v[1])\n}\n",
    "rust": "use std::collections::BTreeMap;\nuse std::io::Read;\nfn main(){let mut s=String::new();std::io::stdin().read_to_string(&mut s).unwrap();"
            "let mut m=BTreeMap::new();for (i,x) in s.split_whitespace().enumerate(){m.insert(i,x.parse::<i64>().unwrap());}"
            'println!("{}",m.values().sum::<i64>());}\n',
    "kotlin": "import java.util.TreeMap\n\nfun main() {\n    val m = TreeMap<Int, Long>()\n"
              "    readLine()!!.trim().split(\" \").forEachIndexed { i, x -> m[i] = x.toLong() }\n    println(m.values.sum())\n}\n",
    "php": "<?php\n$a = json_decode('[' . implode(',', preg_split('/\\s+/', trim(stream_get_contents(STDIN)))) . ']');\n"
           "echo array_sum($a), \"\\n\";\n",
    "ruby": "require 'json'\nrequire 'set'\nputs JSON.parse('[' + $stdin.read.split.join(',') + ']').to_set.sum\n",
    "r": 'library(stats)\nx <- scan(file("stdin"), quiet = TRUE)\ncat(sum(x), "\\n", sep = "")\n',
    "bash": "read -r a b\necho $((a + b)) | sort -n | head -n 1\n",
}
