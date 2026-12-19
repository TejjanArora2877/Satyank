import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from backend.app.auth import (
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
    strong_password,
    create_access_token,
    csrf_token,
    get_current_user,
    require_csrf,
)
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.services.ownership import claim_orphaned_data, sync_chroma_owners

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    password: str
    confirm_password: str
    role: Literal["teacher", "student"]

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str):
        value = value.strip().lower()
        if not EMAIL_RE.match(value):
            raise ValueError("Invalid email address")
        return value


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audit(conn, user_id, event, ip, resource_type=None, resource_id=None):
    conn.execute("""
        INSERT INTO security_audit_log (id, user_id, event, resource_type, resource_id, ip_address, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (str(uuid.uuid4()), user_id, event, resource_type, resource_id, ip, _now_iso()))


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str, csrf: str):
    common = dict(httponly=True, secure=settings.AUTH_COOKIE_SECURE, samesite=settings.AUTH_COOKIE_SAMESITE)
    response.set_cookie("access_token", access_token, max_age=settings.ACCESS_TOKEN_MINUTES * 60, path="/", **common)
    response.set_cookie("refresh_token", refresh_token, max_age=settings.REFRESH_TOKEN_DAYS * 86400, path="/api/auth", httponly=True, secure=settings.AUTH_COOKIE_SECURE, samesite=settings.AUTH_COOKIE_SAMESITE)
    response.set_cookie("csrf_token", csrf, max_age=settings.REFRESH_TOKEN_DAYS * 86400, path="/", httponly=False, secure=settings.AUTH_COOKIE_SECURE, samesite=settings.AUTH_COOKIE_SAMESITE)


@router.post("/register", status_code=201)
def register(payload: RegisterRequest, request: Request):
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match")
    if not strong_password(payload.password):
        raise HTTPException(status_code=400, detail="Password must be at least 12 characters and include uppercase, lowercase, number, and symbol")
    now = _now_iso()
    user_id = str(uuid.uuid4())
    ip = request.client.host if request.client else None
    with get_db() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (payload.email,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        conn.execute("""
            INSERT INTO users (id, full_name, email, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        """, (user_id, payload.full_name.strip(), payload.email, hash_password(payload.password), payload.role, now, now))
        claimed_docs = []
        if payload.role == "teacher":
            conn.execute("INSERT INTO teacher_profiles (id, user_id) VALUES (?, ?)", (str(uuid.uuid4()), user_id))
            # The first teacher on an install upgraded from before accounts takes its existing data
            _, claimed_docs = claim_orphaned_data(conn)
        else:
            conn.execute("INSERT INTO student_profiles (id, user_id) VALUES (?, ?)", (str(uuid.uuid4()), user_id))
        _audit(conn, user_id, "auth.register", ip)
    if claimed_docs:
        try:
            sync_chroma_owners(claimed_docs)
        except Exception:
            logger.exception("Could not set owners in the vector store; startup will retry")
    return {"id": user_id, "full_name": payload.full_name.strip(), "email": payload.email, "role": payload.role}


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response):
    email = payload.email.strip().lower()
    ip = request.client.host if request.client else None
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=settings.AUTH_LOGIN_WINDOW_MINUTES)).isoformat()
    with get_db() as conn:
        # Counted per (email, client IP): counting per email alone would let anyone lock
        # any account out by sending wrong passwords for its address.
        attempts = conn.execute(
            "SELECT COUNT(*) FROM auth_attempts WHERE email = ? AND ip_address IS ? AND succeeded = 0 AND attempted_at >= ?",
            (email, ip, cutoff),
        ).fetchone()[0]
        if attempts >= settings.AUTH_LOGIN_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many login attempts. Please try again later.")

        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        valid = bool(user and user["is_active"] and verify_password(payload.password, user["password_hash"]))
        conn.execute("INSERT INTO auth_attempts (id, email, ip_address, succeeded, attempted_at) VALUES (?, ?, ?, ?, ?)",
                     (str(uuid.uuid4()), email, ip, 1 if valid else 0, _now_iso()))
        if not valid:
            _audit(conn, user["id"] if user else None, "auth.login_failed", ip)
            # Commit before raising: get_db rolls back on an exception, which would drop
            # the failed attempt and leave the rate limit above counting nothing.
            conn.commit()
            raise HTTPException(status_code=401, detail="Invalid email or password")

        refresh = generate_refresh_token()
        refresh_hash = hash_refresh_token(refresh)
        expires = (datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_DAYS)).isoformat()
        conn.execute("""
            INSERT INTO refresh_sessions (id, user_id, hashed_refresh_token, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (str(uuid.uuid4()), user["id"], refresh_hash, expires, _now_iso()))
        _audit(conn, user["id"], "auth.login", ip)

    access = create_access_token(user["id"], user["role"])
    csrf = csrf_token()
    _set_auth_cookies(response, access, refresh, csrf)
    return {
        "user": {"id": user["id"], "full_name": user["full_name"], "email": user["email"], "role": user["role"]},
        "csrf_token": csrf,
    }


@router.post("/refresh")
def refresh(request: Request, response: Response):
    refresh = request.cookies.get("refresh_token")
    if not refresh:
        raise HTTPException(status_code=401, detail="Session expired")
    refresh_hash = hash_refresh_token(refresh)
    with get_db() as conn:
        session = conn.execute("""
            SELECT rs.*, u.full_name, u.email, u.role, u.is_active
            FROM refresh_sessions rs JOIN users u ON u.id = rs.user_id
            WHERE rs.hashed_refresh_token = ?
        """, (refresh_hash,)).fetchone()
        if not session or session["revoked_at"] or not session["is_active"]:
            raise HTTPException(status_code=401, detail="Session expired or revoked")
        if datetime.fromisoformat(session["expires_at"]).replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
            raise HTTPException(status_code=401, detail="Session expired")

        new_refresh = generate_refresh_token()
        new_hash = hash_refresh_token(new_refresh)
        expires = (datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_DAYS)).isoformat()
        conn.execute("UPDATE refresh_sessions SET revoked_at = ?, replaced_by = ? WHERE id = ?",
                     (_now_iso(), new_hash, session["id"]))
        conn.execute("""
            INSERT INTO refresh_sessions (id, user_id, hashed_refresh_token, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (str(uuid.uuid4()), session["user_id"], new_hash, expires, _now_iso()))

    access = create_access_token(session["user_id"], session["role"])
    csrf = request.cookies.get("csrf_token") or csrf_token()
    _set_auth_cookies(response, access, new_refresh, csrf)
    return {
        "user": {"id": session["user_id"], "full_name": session["full_name"], "email": session["email"], "role": session["role"]},
        "csrf_token": csrf,
    }


@router.post("/logout")
def logout(request: Request, response: Response, current=Depends(require_csrf)):
    refresh = request.cookies.get("refresh_token")
    with get_db() as conn:
        if refresh:
            conn.execute("UPDATE refresh_sessions SET revoked_at = COALESCE(revoked_at, ?) WHERE hashed_refresh_token = ?",
                         (_now_iso(), hash_refresh_token(refresh)))
        _audit(conn, current["user_id"], "auth.logout", request.client.host if request.client else None)
    response.delete_cookie("access_token", path="/")
    response.delete_cookie("refresh_token", path="/api/auth")
    response.delete_cookie("csrf_token", path="/")
    return {"message": "Logged out successfully"}


@router.get("/me")
def me(current=Depends(get_current_user)):
    return current


@router.put("/me")
def update_me(payload: ProfileUpdateRequest, current=Depends(require_csrf)):
    with get_db() as conn:
        conn.execute("UPDATE users SET full_name = ?, updated_at = ? WHERE id = ?",
                     (payload.full_name.strip(), _now_iso(), current["user_id"]))
    return {"user_id": current["user_id"], "full_name": payload.full_name.strip(), "email": current["email"], "role": current["role"]}
