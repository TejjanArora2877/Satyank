"""The code a student starts from: the teacher's starter for the language, else the
function's signature (function problems), else a template that reads standard input."""
from __future__ import annotations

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
}


def for_problem(p: Dict[str, Any], language: str) -> str:
    if p["starter"].get(language):
        return p["starter"][language]
    if p["kind"] == "function":
        return functions.starter(functions.parse_signature(p["signature"]), language)
    return STDIO_TEMPLATES.get(registry.get(language).family, "")
