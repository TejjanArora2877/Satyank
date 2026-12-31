"""Runs a student's SQL on an in-memory SQLite database (inside the code sandbox).

stdin: the test's setup script. argv[1]: the student's SQL. stdout: the result of the last
statement that returns rows, as {"columns": [...], "rows": [[...], ...]}.
"""
import json
import sqlite3
import sys


def statements(sql):
    out, buf = [], ""
    for ch in sql:
        buf += ch
        if ch == ";" and sqlite3.complete_statement(buf):
            if buf.strip(" \t\r\n;"):
                out.append(buf)
            buf = ""
    if buf.strip():
        out.append(buf)
    return out


def cell(value):
    if isinstance(value, bytes):
        return "x'" + value.hex() + "'"
    return value


def deny_attach(action, *_):
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def main():
    with open(sys.argv[1], encoding="utf-8") as fh:
        query = fh.read()
    setup = sys.stdin.buffer.read().decode("utf-8")
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("PRAGMA trusted_schema = OFF")
    try:
        con.executescript(setup)
    except sqlite3.Error as exc:
        sys.stderr.write(f"The test's setup script failed: {exc}\n")
        sys.exit(3)
    con.set_authorizer(deny_attach)
    parts = statements(query)
    if not parts:
        sys.stderr.write("SQL error: there is no statement to run\n")
        sys.exit(1)
    result = None
    for number, stmt in enumerate(parts, 1):
        try:
            cur = con.execute(stmt)
            if cur.description is not None:
                rows = cur.fetchall()
                result = {"columns": [d[0] for d in cur.description], "rows": [[cell(v) for v in r] for r in rows]}
        except sqlite3.Error as exc:
            where = f" (statement {number})" if len(parts) > 1 else ""
            sys.stderr.write(f"SQL error{where}: {exc}\n")
            sys.exit(1)
    sys.stdout.write(json.dumps(result if result is not None else {"columns": [], "rows": None},
                                ensure_ascii=False))


main()
