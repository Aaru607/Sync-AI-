from __future__ import annotations

from collections.abc import Callable
import hashlib
from typing import NamedTuple

from fastapi import Depends, Header, HTTPException, Request


class AuthContext(NamedTuple):
    label: str
    company_id: str
    role: str


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="invalid_or_missing_token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer_token(authorization: str | None) -> str:
    if authorization is None:
        raise _unauthorized()
    parts = authorization.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise _unauthorized()
    token = parts[1]
    if not token or any(ch.isspace() for ch in token) or "\x00" in token:
        raise _unauthorized()
    return token


def get_current_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> AuthContext:
    token = _extract_bearer_token(authorization)
    digest = hash_token(token)

    pool = request.app.state.pool
    with pool.connection() as conn:
        with conn.transaction():
            row = conn.execute(
                "SELECT label, company_id, role FROM credentials WHERE token_sha256 = %s",
                (digest,),
            ).fetchone()

    if row is None:
        raise _unauthorized()

    return AuthContext(label=row[0], company_id=row[1], role=row[2])


def require_roles(*allowed_roles: str) -> Callable[[AuthContext], AuthContext]:
    allowed = frozenset(allowed_roles)

    def _check_role(auth: AuthContext = Depends(get_current_auth)) -> AuthContext:
        if auth.role not in allowed:
            raise HTTPException(status_code=403, detail="forbidden")
        return auth

    return _check_role
