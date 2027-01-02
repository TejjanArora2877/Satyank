"""
Problem packages: one ZIP holding everything about a problem, to move it between Satyank
installations (a teacher's laptop and the college server) or share it with colleagues.

    problem.json      settings, groups, which file is which test, solutions
    statement.md      the statement
    tests/<n>.in      inputs; tests/<n>.ans answers
    solutions/<n>.<ext>
    manifest.json     sha256 of every other file (checked on import)

An imported problem starts as a draft: time limits depend on the computer, so it must be
validated again where it will be used.
"""
from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict

from backend.app.config import settings
from backend.app.errors import UserFacingError

from . import store, ziputil
from .languages import registry

FORMAT = "satyank-problem"
FORMAT_VERSION = 1


def export_problem(problem_id: str, user) -> bytes:
    p = store.get_problem(problem_id, user)
    files: Dict[str, bytes] = {"statement.md": p["statement"].encode("utf-8")}
    groups = []
    n = 0
    for g in p["groups"]:
        tests = []
        for t in g["tests"]:
            n += 1
            entry = {"name": t["name"], "input": f"tests/{n:03d}.in", "answer": None}
            files[entry["input"]] = store.read_test(problem_id, t["id"], "input") or b""
            ans = store.read_test(problem_id, t["id"], "answer")
            if ans is not None:
                entry["answer"] = f"tests/{n:03d}.ans"
                files[entry["answer"]] = ans
            tests.append(entry)
        groups.append({"name": g["name"], "points": g["points"], "scoring": g["scoring"],
                       "is_sample": g["is_sample"], "tests": tests})
    solutions = []
    for i, s in enumerate(p["solutions"], 1):
        ext = registry.get(s["language"]).extensions[0]
        name = f"solutions/{i:02d}{ext}"
        files[name] = s["source"].encode("utf-8")
        solutions.append({"name": s["name"], "language": s["language"], "expected": s["expected"],
                          "is_main": s["is_main"], "file": name})
    meta = {
        "format": FORMAT, "format_version": FORMAT_VERSION, "title": p["title"], "difficulty": p["difficulty"],
        "tags": p["tags"], "kind": p["kind"], "time_limit_ms": p["time_limit_ms"], "memory_mb": p["memory_mb"],
        "output_limit_mb": p["output_limit_mb"], "input_file": p["input_file"], "output_file": p["output_file"],
        "checker": p["checker"], "validator": p["validator"], "languages": p["languages"],
        "time_factors": p["time_factors"], "starter": p["starter"], "signature": p["signature"],
        "groups": groups, "solutions": solutions,
    }
    files["problem.json"] = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    manifest = {"files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(name, data)
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    return buf.getvalue()


def import_problem(zip_path: Path, user) -> Dict[str, Any]:
    work = settings.UPLOADS_DIR / f"package_{uuid.uuid4().hex}"
    try:
        entries = {e.path: e for e in ziputil.extract(zip_path, work, max_files=2 * store.MAX_TESTS + 100,
                                                       max_total_bytes=store.MAX_TESTS_TOTAL_BYTES,
                                                       max_file_bytes=store.MAX_TEST_BYTES)}

        def read(name: str) -> bytes:
            if name not in entries:
                raise UserFacingError(f"The package is missing {name}.")
            return entries[name].file.read_bytes()

        try:
            manifest = json.loads(read("manifest.json"))
            meta = json.loads(read("problem.json"))
        except ValueError as exc:
            raise UserFacingError("This is not a Satyank problem package (its description can't be read).") from exc
        if meta.get("format") != FORMAT:
            raise UserFacingError("This is not a Satyank problem package.")
        if int(meta.get("format_version", 0)) > FORMAT_VERSION:
            raise UserFacingError("The package was made by a newer version of Satyank. Update Satyank to import it.")
        listed = manifest.get("files") or {}
        for name, digest in listed.items():
            if hashlib.sha256(read(name)).hexdigest() != digest:
                raise UserFacingError(f"The package is damaged: {name} doesn't match its checksum.")

        def listed_file(name: str) -> bytes:
            if name not in listed:
                raise UserFacingError(f"The package lists {name} but has no checksum for it.")
            return read(name)

        fields = {k: meta.get(k) for k in ("title", "difficulty", "tags", "kind", "time_limit_ms", "memory_mb",
                                           "output_limit_mb", "input_file", "output_file", "checker", "validator",
                                           "languages", "time_factors", "starter", "signature") if meta.get(k) is not None}
        fields["statement"] = listed_file("statement.md").decode("utf-8") if "statement.md" in listed else ""
        p = store.create_problem(fields, user)
        try:
            groups = meta.get("groups") or []
            store.save_groups(p["id"], [{"name": g["name"], "points": g.get("points", 0),
                                         "scoring": g.get("scoring", "proportional"), "is_sample": g.get("is_sample")}
                                        for g in groups] or [{"name": "main", "points": 100}], user)
            items = []
            for g in groups:
                for t in g.get("tests") or []:
                    ans = listed_file(t["answer"]) if t.get("answer") else None
                    items.append((g["name"], t["name"], listed_file(t["input"]), ans))
            if items:
                store.add_tests_bulk(p["id"], user, items)
            for s in meta.get("solutions") or []:
                store.save_solution(p["id"], user, {"name": s.get("name"), "language": s.get("language"),
                                                    "expected": s.get("expected", "AC"), "is_main": s.get("is_main"),
                                                    "source": listed_file(s["file"]).decode("utf-8")})
        except BaseException:
            store.delete_problem(p["id"], None)
            raise
        return store.get_problem(p["id"])
    finally:
        ziputil.remove_tree(work)
