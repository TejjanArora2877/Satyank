"""
Upload size limits and error messages that don't expose internal exception text.
"""
import io
import os
import struct
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend.app import main as main_module
from backend.app.main import app
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors import UserFacingError, public_error_message
from backend.app.services.batch_manager import BatchManager
from backend.app.services.text_extractor import TextExtractor
from backend.app.uploads import copy_limited

client = TestClient(app)
TINY_MB = 0.001  # about 1 KB


def _assessment_id():
    res = client.post("/assessments", json={
        "title": "Limits Assessment",
        "question": "Define hash function.",
        "model_answer": "A hash function maps data to a fixed-size string.",
        "total_marks": 5.0,
        "doc_scope": "ALL",
        "criteria": [{"name": "Mapping", "description": "Maps data to fixed-size string.", "max_marks": 5.0}],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _uploads():
    return set(os.listdir(settings.UPLOADS_DIR))


def test_oversized_document_rejected_and_nothing_left_behind(monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCUMENT_UPLOAD_MB", TINY_MB)
    before = _uploads()
    res = client.post(
        "/documents/upload",
        files={"file": ("big.txt", io.BytesIO(b"word " * 2000), "text/plain")},
        data={"title": "Too Big", "doc_type": "textbook"},
    )
    assert res.status_code == 413
    assert "limit" in res.json()["detail"]
    assert _uploads() == before
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE title = 'Too Big'").fetchone()[0] == 0


def test_empty_document_rejected():
    res = client.post(
        "/documents/upload",
        files={"file": ("empty.txt", io.BytesIO(b""), "text/plain")},
        data={"title": "Empty", "doc_type": "textbook"},
    )
    assert res.status_code == 400
    assert "empty" in res.json()["detail"].lower()


def test_unreadable_document_gets_teacher_message_not_500():
    res = client.post(
        "/documents/upload",
        files={"file": ("blank.txt", io.BytesIO(b"   \n\n  "), "text/plain")},
        data={"title": "Blank", "doc_type": "textbook"},
    )
    assert res.status_code == 400
    assert "no readable text" in res.json()["detail"].lower()


def test_oversized_submission_and_zip_rejected(monkeypatch):
    aid = _assessment_id()
    monkeypatch.setattr(settings, "MAX_SUBMISSION_UPLOAD_MB", TINY_MB)
    monkeypatch.setattr(settings, "MAX_BATCH_ZIP_MB", TINY_MB)
    before = _uploads()

    res = client.post("/grading/grade-file", data={"assessment_id": aid},
                      files={"file": ("answer.txt", io.BytesIO(b"x" * 5000), "text/plain")})
    assert res.status_code == 413

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.txt", os.urandom(5000))
    buf.seek(0)
    res = client.post("/grading/batch-zip", data={"assessment_id": aid},
                      files={"file": ("batch.zip", buf, "application/zip")})
    assert res.status_code == 413
    assert _uploads() == before


def test_oversized_request_refused_early_with_cors_headers(monkeypatch):
    monkeypatch.setattr(main_module, "_MAX_REQUEST_BYTES", 100)
    res = client.post(
        "/documents/upload",
        files={"file": ("a.txt", io.BytesIO(b"x" * 1000), "text/plain")},
        data={"title": "T", "doc_type": "textbook"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert res.status_code == 413
    # CORS wraps the size check, so the browser can read this message
    assert res.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_damaged_zip_gets_clear_message(tmp_path):
    aid = _assessment_id()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("answer.txt", b"A" * 200_000)
    data = bytearray(buf.getvalue())
    # Forge the declared uncompressed size: zipfile stops there and the checksum fails
    lh = data.find(b"PK\x03\x04")
    data[lh + 22:lh + 26] = struct.pack("<I", 10)
    cd = data.find(b"PK\x01\x02")
    data[cd + 24:cd + 28] = struct.pack("<I", 10)

    res = client.post("/grading/batch-zip", data={"assessment_id": aid},
                      files={"file": ("batch.zip", io.BytesIO(bytes(data)), "application/zip")})
    assert res.status_code == 400
    assert "damaged" in res.json()["detail"].lower()


def test_unexpected_errors_hide_internal_details(monkeypatch):
    aid = _assessment_id()

    def boom(*args, **kwargs):
        raise RuntimeError("C:\\secret\\internal\\path.py exploded")

    monkeypatch.setattr(TextExtractor, "extract_from_file", boom)
    res = client.post("/grading/grade-file", data={"assessment_id": aid},
                      files={"file": ("answer.txt", io.BytesIO(b"some answer"), "text/plain")})
    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "secret" not in detail and "exploded" not in detail
    assert "reference" in detail


def test_public_error_message_rules():
    assert public_error_message(UserFacingError("Archive too big."), "X") == "Archive too big."
    msg = public_error_message(KeyError("internal_key"), "Grading failed")
    assert msg.startswith("Grading failed (reference ") and "internal_key" not in msg


def test_copy_limited_stops_at_limit():
    out = io.BytesIO()
    assert copy_limited(io.BytesIO(b"x" * 100), out, 100) == 100
    assert copy_limited(io.BytesIO(b"x" * 101), io.BytesIO(), 100) == -1


def test_zip_validation_messages_still_shown(tmp_path):
    zpath = tmp_path / "t.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(UserFacingError, match="traversal"):
        BatchManager.validate_and_extract_zip(str(zpath), str(tmp_path / "out"))
