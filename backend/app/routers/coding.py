"""
The Code module's API for teachers: languages and judge status, the problem bank (tests,
solutions, validation, packages), running and submitting code, and the playground.
Students' endpoints come with assignments.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from backend.app.config import settings
from backend.app.errors import UserFacingError, public_error_message
from backend.app.services.auth.accounts import User
from backend.app.services.auth.deps import require_admin, require_staff
from backend.app.services.coding import functions, packages, queue, store, submissions, validation
from backend.app.services.coding.languages import registry
from backend.app.uploads import mb_to_bytes, save_upload_limited

router = APIRouter(prefix="/coding", tags=["Code"], dependencies=[Depends(require_staff)])

TEST_PREVIEW_BYTES = 64 * 1024


@contextmanager
def errors(summary: str):
    try:
        yield
    except HTTPException:
        raise
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Not found.")
    except submissions.RateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": str(exc.retry_after)})
    except UserFacingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=public_error_message(exc, summary))


def _save_upload(upload: UploadFile, max_mb: float, label: str) -> Path:
    settings.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    path = settings.UPLOADS_DIR / f"code_upload_{uuid.uuid4().hex}"
    save_upload_limited(upload, str(path), mb_to_bytes(max_mb), label)
    return path


# ─── Languages and the judge ─────────────────────────────────────────────────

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


@router.get("/languages")
def list_languages() -> List[Dict[str, Any]]:
    out = []
    for lid, lang in registry.all_languages().items():
        out.append({"id": lid, "name": lang.name, "family": lang.family, "extensions": lang.extensions,
                    "editor": lang.editor, "available": registry.availability(lang) is None,
                    "unavailable_reason": registry.availability(lang), "functions": lid in functions.LANGUAGES,
                    "template": STDIO_TEMPLATES.get(lang.family, "")})
    return out


@router.get("/status")
def judge_status() -> Dict[str, Any]:
    from backend.app.database import get_db
    from backend.app.services.coding.sandbox import selftest

    report = selftest.report()
    with get_db() as conn:
        queued = conn.execute("SELECT COUNT(*) FROM code_jobs WHERE status = 'queued'").fetchone()[0]
        running = conn.execute("SELECT COUNT(*) FROM code_jobs WHERE status = 'running'").fetchone()[0]
    return {"sandbox": report.sandbox, "safe": report.passed, "summary": report.summary(),
            "workers": queue.worker_count(), "running": queue.service.running, "queued": queued, "judging": running}


@router.get("/status/selftest", dependencies=[Depends(require_admin)])
def selftest_report() -> Dict[str, Any]:
    from backend.app.services.coding.sandbox import selftest

    return selftest.report().to_dict()


# ─── Running code ────────────────────────────────────────────────────────────

class RunRequest(BaseModel):
    language: str
    source: str = Field(max_length=1_000_000)
    stdin: Optional[str] = Field(default=None, max_length=1_100_000)


@router.post("/runs", status_code=202)
def playground_run(body: RunRequest, user: User = Depends(require_staff)):
    with errors("Running the code failed"):
        return submissions.create("playground", user, body.language, body.source.encode("utf-8"),
                                  stdin=body.stdin or "")


def _visible_submission(sid: str, user) -> Dict[str, Any]:
    s = submissions.get_submission(sid)
    if s is None or not submissions.visible(s, user):
        raise HTTPException(status_code=404, detail="Not found.")
    return s


@router.get("/judgments/{judgment_id}")
def get_judgment(judgment_id: str, user: User = Depends(require_staff)):
    j = submissions.get_judgment(judgment_id)
    if j is None:
        raise HTTPException(status_code=404, detail="Not found.")
    _visible_submission(j["submission_id"], user)
    return j


@router.get("/submissions/{submission_id}")
def get_submission(submission_id: str, user: User = Depends(require_staff)):
    return _visible_submission(submission_id, user)


@router.post("/submissions/{submission_id}/rejudge")
def rejudge_submission(submission_id: str, user: User = Depends(require_staff)):
    s = _visible_submission(submission_id, user)
    if s["kind"] in ("playground", "run"):
        raise HTTPException(status_code=400, detail="Only submitted and graded code is rejudged.")
    return {"queued": submissions.rejudge([submission_id], user)}


# ─── Problems ────────────────────────────────────────────────────────────────

class ProblemFields(BaseModel):
    title: Optional[str] = None
    statement: Optional[str] = None
    difficulty: Optional[str] = None
    tags: Optional[List[str]] = None
    kind: Optional[str] = None
    time_limit_ms: Optional[int] = None
    memory_mb: Optional[int] = None
    output_limit_mb: Optional[float] = None
    input_file: Optional[str] = None
    output_file: Optional[str] = None
    checker: Optional[Dict[str, Any]] = None
    validator: Optional[Dict[str, Any]] = None
    languages: Optional[List[str]] = None
    time_factors: Optional[Dict[str, float]] = None
    starter: Optional[Dict[str, str]] = None
    signature: Optional[Dict[str, Any]] = None


def _fields(body: ProblemFields) -> Dict[str, Any]:
    return {k: getattr(body, k) for k in body.model_fields_set}


@router.get("/problems")
def list_problems(query: str = "", kind: str = "", user: User = Depends(require_staff)):
    return store.list_problems(user, query, kind)


@router.post("/problems", status_code=201)
def create_problem(body: ProblemFields, user: User = Depends(require_staff)):
    with errors("Creating the problem failed"):
        return store.create_problem(_fields(body), user)


@router.post("/problems/import", status_code=201)
def import_problem(file: UploadFile = File(...), user: User = Depends(require_staff)):
    path = _save_upload(file, settings.MAX_BATCH_ZIP_MB, "The package")
    try:
        with errors("Importing the problem failed"):
            return packages.import_problem(path, user)
    finally:
        path.unlink(missing_ok=True)


@router.get("/problems/{problem_id}")
def get_problem(problem_id: str, user: User = Depends(require_staff)):
    with errors("Loading the problem failed"):
        p = store.get_problem(problem_id, user)
        p["jobs"] = {"validate": validation.job_state("validate", problem_id),
                     "generate": validation.job_state("generate", problem_id)}
        p["allowed_languages"] = store.allowed_languages(p)
        p["may_edit"] = store.may_change(user, p["owner_id"])
        return p


@router.patch("/problems/{problem_id}")
def update_problem(problem_id: str, body: ProblemFields, user: User = Depends(require_staff)):
    with errors("Saving the problem failed"):
        return store.update_problem(problem_id, _fields(body), user)


@router.delete("/problems/{problem_id}", status_code=204)
def delete_problem(problem_id: str, user: User = Depends(require_staff)):
    with errors("Deleting the problem failed"):
        p = store.get_problem(problem_id, user)
        if not store.may_change(user, p["owner_id"]):
            raise HTTPException(status_code=403, detail="Only the problem's owner or an admin can delete it.")
        store.delete_problem(problem_id, user)
    return Response(status_code=204)


class ReadyRequest(BaseModel):
    ready: bool


@router.post("/problems/{problem_id}/ready")
def set_ready(problem_id: str, body: ReadyRequest, user: User = Depends(require_staff)):
    with errors("Saving the problem failed"):
        return store.set_ready(problem_id, user, body.ready)


@router.get("/problems/{problem_id}/starter")
def starter_code(problem_id: str, language: str, user: User = Depends(require_staff)):
    with errors("Loading the starter code failed"):
        p = store.get_problem(problem_id, user)
        if language not in store.allowed_languages(p):
            raise UserFacingError("This problem can't be solved in that language.")
        if p["starter"].get(language):
            return {"source": p["starter"][language]}
        if p["kind"] == "function":
            return {"source": functions.starter(functions.parse_signature(p["signature"]), language)}
        return {"source": STDIO_TEMPLATES.get(registry.get(language).family, "")}


class GroupsRequest(BaseModel):
    groups: List[Dict[str, Any]]


@router.put("/problems/{problem_id}/groups")
def save_groups(problem_id: str, body: GroupsRequest, user: User = Depends(require_staff)):
    with errors("Saving the groups failed"):
        return store.save_groups(problem_id, body.groups, user)


class TestRequest(BaseModel):
    input: Optional[str] = Field(default=None, max_length=8_000_000)
    answer: Optional[str] = Field(default=None, max_length=8_000_000)
    group: Optional[str] = None
    name: Optional[str] = None
    clear_answer: bool = False


@router.post("/problems/{problem_id}/tests", status_code=201)
def add_test(problem_id: str, body: TestRequest, user: User = Depends(require_staff)):
    with errors("Adding the test failed"):
        return store.add_test(problem_id, user, (body.input or "").encode("utf-8"),
                              body.answer.encode("utf-8") if body.answer is not None else None, body.group, body.name)


@router.post("/problems/{problem_id}/tests/upload")
def upload_tests(problem_id: str, file: UploadFile = File(...), replace: bool = Form(False),
                 user: User = Depends(require_staff)):
    path = _save_upload(file, settings.MAX_BATCH_ZIP_MB, "The ZIP of tests")
    try:
        with errors("Importing the tests failed"):
            return store.import_tests_zip(problem_id, path, user, replace)
    finally:
        path.unlink(missing_ok=True)


@router.patch("/problems/{problem_id}/tests/{test_id}")
def update_test(problem_id: str, test_id: str, body: TestRequest, user: User = Depends(require_staff)):
    with errors("Saving the test failed"):
        return store.update_test(problem_id, test_id, user,
                                 body.input.encode("utf-8") if body.input is not None else None,
                                 body.answer.encode("utf-8") if body.answer is not None else None,
                                 body.group, body.clear_answer)


class IdsRequest(BaseModel):
    ids: List[str]


@router.post("/problems/{problem_id}/tests/delete")
def delete_tests(problem_id: str, body: IdsRequest, user: User = Depends(require_staff)):
    with errors("Deleting the tests failed"):
        return store.delete_tests(problem_id, body.ids, user)


@router.put("/problems/{problem_id}/tests/order")
def reorder_tests(problem_id: str, body: IdsRequest, user: User = Depends(require_staff)):
    with errors("Saving the order failed"):
        return store.reorder_tests(problem_id, body.ids, user)


@router.get("/problems/{problem_id}/tests/{test_id}/{which}")
def read_test(problem_id: str, test_id: str, which: str, download: bool = Query(False),
              user: User = Depends(require_staff)):
    if which not in ("input", "answer"):
        raise HTTPException(status_code=404, detail="Not found.")
    with errors("Reading the test failed"):
        store.get_problem(problem_id, user)
        data = store.read_test(problem_id, test_id, which, 0 if download else TEST_PREVIEW_BYTES + 1)
    if data is None:
        raise HTTPException(status_code=404, detail="Not found.")
    if download:
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{test_id}.{"in" if which == "input" else "ans"}"'})
    truncated = len(data) > TEST_PREVIEW_BYTES
    return {"text": data[:TEST_PREVIEW_BYTES].decode("utf-8", errors="replace"), "truncated": truncated}


class SolutionRequest(BaseModel):
    name: str = ""
    language: str
    source: str = Field(max_length=1_000_000)
    expected: str = "AC"
    is_main: bool = False


@router.post("/problems/{problem_id}/solutions", status_code=201)
def add_solution(problem_id: str, body: SolutionRequest, user: User = Depends(require_staff)):
    with errors("Saving the solution failed"):
        return store.save_solution(problem_id, user, body.model_dump())


@router.put("/problems/{problem_id}/solutions/{solution_id}")
def update_solution(problem_id: str, solution_id: str, body: SolutionRequest, user: User = Depends(require_staff)):
    with errors("Saving the solution failed"):
        return store.save_solution(problem_id, user, body.model_dump(), solution_id)


@router.delete("/problems/{problem_id}/solutions/{solution_id}")
def delete_solution(problem_id: str, solution_id: str, user: User = Depends(require_staff)):
    with errors("Deleting the solution failed"):
        return store.delete_solution(problem_id, solution_id, user)


@router.post("/problems/{problem_id}/validate", status_code=202)
def validate_problem(problem_id: str, user: User = Depends(require_staff)):
    with errors("Starting validation failed"):
        return validation.request("validate", problem_id, user)


@router.post("/problems/{problem_id}/generate-answers", status_code=202)
def generate_answers(problem_id: str, user: User = Depends(require_staff)):
    with errors("Starting answer generation failed"):
        return validation.request("generate", problem_id, user)


@router.get("/problems/{problem_id}/jobs")
def problem_jobs(problem_id: str, user: User = Depends(require_staff)):
    with errors("Loading the problem failed"):
        p = store.get_problem(problem_id, user)
        return {"validate": validation.job_state("validate", problem_id),
                "generate": validation.job_state("generate", problem_id),
                "validation": p["validation"], "version": p["version"], "status": p["status"], "ready": p["ready"]}


@router.post("/problems/{problem_id}/run", status_code=202)
def run_on_problem(problem_id: str, body: RunRequest, user: User = Depends(require_staff)):
    """Runs on the sample tests, or on the given input."""
    with errors("Running the code failed"):
        p = store.get_problem(problem_id, user)
        return submissions.create("run", user, body.language, body.source.encode("utf-8"), problem=p, stdin=body.stdin)


@router.post("/problems/{problem_id}/submit", status_code=202)
def submit_to_problem(problem_id: str, body: RunRequest, user: User = Depends(require_staff)):
    with errors("Submitting the code failed"):
        p = store.get_problem(problem_id, user)
        return submissions.create("submit", user, body.language, body.source.encode("utf-8"), problem=p)


@router.get("/problems/{problem_id}/export")
def export_problem(problem_id: str, user: User = Depends(require_staff)):
    with errors("Exporting the problem failed"):
        p = store.get_problem(problem_id, user)
        data = packages.export_problem(problem_id, user)
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in p["title"])[:60].strip("-") or "problem"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.satyank-problem.zip"'})


@router.get("/problems/{problem_id}/submissions")
def problem_submissions(problem_id: str, user: User = Depends(require_staff)):
    """Your own Run and Submit history on this problem (newest first)."""
    from backend.app.database import get_db

    with errors("Loading the submissions failed"):
        store.get_problem(problem_id, user)
        with get_db() as conn:
            rows = conn.execute("""SELECT s.id, s.kind, s.language, s.created_at, j.id AS judgment_id, j.status, j.verdict,
                                          j.score, j.max_score FROM code_submissions s
                                   LEFT JOIN code_judgments j ON j.submission_id = s.id AND j.is_current = 1
                                   WHERE s.problem_id = ? AND s.user_id = ? AND s.kind IN ('run', 'submit')
                                   ORDER BY s.created_at DESC LIMIT 50""", (problem_id, user.id)).fetchall()
        return [dict(r) for r in rows]


@router.get("/problems/{problem_id}/statement.md", response_class=PlainTextResponse)
def statement(problem_id: str, user: User = Depends(require_staff)):
    with errors("Loading the statement failed"):
        return store.get_problem(problem_id, user)["statement"]
