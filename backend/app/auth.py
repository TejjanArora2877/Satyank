import base64
import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, Request, status

from backend.app.config import settings
from backend.app.database import get_db


class UserRole(str, Enum):
    TEACHER = "teacher"
    STUDENT = "student"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utcnow().isoformat()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def strong_password(password: str) -> bool:
    return (
        len(password) >= 12
        and any(c.islower() for c in password)
        and any(c.isupper() for c in password)
        and any(c.isdigit() for c in password)
        and any(not c.isalnum() for c in password)
    )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def create_access_token(user_id: str, role: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user_id,
        "role": role,
        "iat": int(utcnow().timestamp()),
        "exp": int((utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_MINUTES)).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    encoded = f"{_b64(json.dumps(header, separators=(',', ':')).encode())}.{_b64(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = hmac.new(settings.JWT_SECRET.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64(signature)}"


def decode_access_token(token: str) -> dict:
    try:
        header, payload, signature = token.split(".")
        if json.loads(_b64decode(header)).get("alg") != "HS256":
            raise ValueError("unsupported algorithm")
        encoded = f"{header}.{payload}"
        expected = hmac.new(settings.JWT_SECRET.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64(expected), signature):
            raise ValueError("invalid signature")
        claims = json.loads(_b64decode(payload))
        if int(claims["exp"]) < int(utcnow().timestamp()):
            raise ValueError("expired")
        if claims.get("role") not in (UserRole.TEACHER.value, UserRole.STUDENT.value):
            raise ValueError("invalid role")
        return claims
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=401, detail="Invalid or expired session", headers={"WWW-Authenticate": "Bearer"})


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def csrf_token() -> str:
    return secrets.token_urlsafe(32)


def get_access_token(request: Request) -> Optional[str]:
    authorization = request.headers.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return request.cookies.get("access_token")


def get_current_user(request: Request) -> dict:
    token = get_access_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
    claims = decode_access_token(token)
    with get_db() as conn:
        user = conn.execute(
            "SELECT id, full_name, email, role, is_active FROM users WHERE id = ?",
            (claims["sub"],),
        ).fetchone()
    if not user or not bool(user["is_active"]):
        raise HTTPException(status_code=401, detail="Account is inactive or unavailable")
    return {
        "user_id": user["id"],
        "full_name": user["full_name"],
        "email": user["email"],
        "role": user["role"],
    }


def require_role(*roles: UserRole):
    def dependency(current=Depends(get_current_user)):
        allowed = {r.value for r in roles}
        if current["role"] not in allowed:
            raise HTTPException(status_code=403, detail="Not enough permissions")
        return current
    return dependency


def audit_event(conn, user_id: Optional[str], event: str, resource_type: Optional[str] = None,
                resource_id: Optional[str] = None, ip: Optional[str] = None) -> None:
    """Writes one security_audit_log row on the caller's connection (same transaction)."""
    conn.execute("""
        INSERT INTO security_audit_log (id, user_id, event, resource_type, resource_id, ip_address, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (str(uuid.uuid4()), user_id, event, resource_type, resource_id, ip, iso_now()))


def require_csrf(request: Request, current=Depends(get_current_user)):
    authorization = request.headers.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return current

    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    allowed_origins = {"http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:3000", "http://localhost:3000"}
    source = origin
    if not source and referer:
        from urllib.parse import urlparse
        parsed = urlparse(referer)
        source = f"{parsed.scheme}://{parsed.netloc}"
    if source in allowed_origins:
        return current

    cookie = request.cookies.get("csrf_token")
    header = request.headers.get("x-csrf-token")
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    return current
