"""The code a student starts from: the teacher's starter for the language, else the
function's signature (function problems), else a template that reads standard input
(or, for web problems, the files of an empty page)."""
from __future__ import annotations

import json
from typing import Any, Dict

from . import functions
from .languages import registry

STDIO_TEMPLATES = {
    "c": "#include <stdio.h>\n\nint main(void) {\n    \n    return 0;\n}\n",
    "cpp": "#include <bits/stdc++.h>\nusing namespace std;\n\nint main() {\n    ios::sync_with_stdio(false);\n"
           "    cin.tie(nullptr);\n    \n    return 0;\n}\n",
    "java": "import java.util.*;\nimport java.io.*;\n\npublic class Main {\n    public static void main(String[] args) "
            "throws IOException {\n        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));\n"
            "        \n    }\n}\n",
    "python": "import sys\n\n\ndef main():\n    data = sys.stdin.read().split()\n    \n\n\nmain()\n",
    "javascript": "const lines = require(\"fs\").readFileSync(0, \"utf8\").split(\"\\n\");\n\n",
    "typescript": "const lines: string[] = require(\"fs\").readFileSync(0, \"utf8\").split(\"\\n\");\n\n",
    "sql": "-- Write one query; its result is compared with the expected rows\nSELECT\n",
    "csharp": "using System;\nusing System.IO;\nusing System.Linq;\nusing System.Collections.Generic;\n\n"
              "class Program\n{\n    static void Main()\n    {\n        var input = Console.In.ReadToEnd()"
              ".Split((char[])null, StringSplitOptions.RemoveEmptyEntries);\n        \n    }\n}\n",
    "go": "package main\n\nimport (\n\t\"bufio\"\n\t\"fmt\"\n\t\"os\"\n)\n\nfunc main() {\n"
          "\tin := bufio.NewReader(os.Stdin)\n\tout := bufio.NewWriter(os.Stdout)\n\tdefer out.Flush()\n\n"
          "\tvar n int\n\tfmt.Fscan(in, &n)\n\t\n}\n",
    "rust": "use std::io::{self, Read, Write};\n\nfn main() {\n    let mut input = String::new();\n"
            "    io::stdin().read_to_string(&mut input).unwrap();\n    let mut it = input.split_ascii_whitespace();\n"
            "    let out = io::stdout();\n    let mut out = io::BufWriter::new(out.lock());\n    \n}\n",
    "kotlin": "import java.io.*\nimport java.util.*\n\nfun main() {\n    val reader = BufferedReader(InputStreamReader(System.`in`))\n"
              "    \n}\n",
    "php": "<?php\n$input = stream_get_contents(STDIN);\n$tokens = preg_split('/\\s+/', trim($input));\n\n",
    "ruby": "input = $stdin.read.split\n\n",
    "r": "con <- file(\"stdin\")\nlines <- readLines(con)\nclose(con)\n\n",
    "bash": "#!/bin/bash\nread -r n\n\n",
}


# Web problems start from these files; the source is a JSON bundle {"files": {...}}
WEB_FILES = {
    "html": {
        "index.html": "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n  <meta charset=\"utf-8\">\n"
                      "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
                      "  <title>My page</title>\n  <link rel=\"stylesheet\" href=\"style.css\">\n</head>\n<body>\n"
                      "  <h1>Hello</h1>\n\n  <script src=\"script.js\"></script>\n</body>\n</html>\n",
        "style.css": "body {\n  font-family: system-ui, sans-serif;\n  margin: 2rem;\n}\n",
        "script.js": "// Runs after the page has loaded\n",
    },
    "react": {
        "App.jsx": "import { useState } from 'react';\nimport './style.css';\n\nexport default function App() {\n"
                   "  const [count, setCount] = useState(0);\n  return (\n    <main>\n      <h1>Hello</h1>\n"
                   "      <button onClick={() => setCount(count + 1)}>Clicked {count} times</button>\n"
                   "    </main>\n  );\n}\n",
        "style.css": "body {\n  font-family: system-ui, sans-serif;\n  margin: 2rem;\n}\n",
    },
}


def web_bundle(language: str) -> str:
    return json.dumps({"files": WEB_FILES[language]}, ensure_ascii=False)


def for_problem(p: Dict[str, Any], language: str) -> str:
    if p["starter"].get(language):
        return p["starter"][language]
    if p["kind"] == "function":
        return functions.starter(functions.parse_signature(p["signature"]), language)
    if language in WEB_FILES:
        return web_bundle(language)
    return STDIO_TEMPLATES.get(registry.get(language).family, "")
