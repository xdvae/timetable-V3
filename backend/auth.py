"""Supabase Auth JWT (JWKS) verification and single-institution RBAC.

Supports:
* Asymmetric Supabase JWT verification via JWKS
  (``https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json``)
  with in-memory key caching (no legacy HS256 shared secrets).
* Resolving ``user_profiles`` by Supabase ``auth.users.id`` (``sub`` claim),
  rejecting inactive accounts (``is_active = false``) with 403.
* ``@require_role(*allowed_roles)`` decorator for ``admin``, ``coordinator``,
  and ``viewer`` boundaries.
* Clean test-fixture injection via ``current_user`` / ``g.current_user`` or
  mocking ``verify_supabase_jwt``.
"""
from dataclasses import dataclass
from functools import wraps
import json
import os
import time
import urllib.error
import urllib.request

from flask import g, request
import jwt
from jwt import PyJWKClient

from backend import errors as error_contract
from backend.models import db, UserProfile

VALID_ROLES = ("admin", "coordinator", "viewer")

_JWKS_CACHE = {}
_JWKS_TTL_SECONDS = 300


@dataclass
class AuthenticatedUser:
    """Normalized user object attached to ``flask.g.current_user``."""
    id: str
    email: str
    full_name: str
    role: str
    is_active: bool = True

    @property
    def username(self):
        return self.email


def _supabase_url() -> str:
    return (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")


def _jwks_url() -> str:
    base = _supabase_url()
    if not base:
        raise ValueError("SUPABASE_URL is not configured.")
    return f"{base}/auth/v1/.well-known/jwks.json"


def _get_jwk_client(jwks_url: str) -> PyJWKClient:
    now = time.monotonic()
    cached = _JWKS_CACHE.get(jwks_url)
    if cached and (now - cached[1]) < _JWKS_TTL_SECONDS:
        return cached[0]
    client = PyJWKClient(jwks_url, cache_keys=True, lifespan=_JWKS_TTL_SECONDS)
    _JWKS_CACHE[jwks_url] = (client, now)
    return client


def clear_jwks_cache():
    """Clear the in-memory JWKS cache (useful in tests)."""
    _JWKS_CACHE.clear()


def verify_supabase_jwt(token: str) -> dict:
    """Verify a Supabase access token using the project's public JWKS."""
    jwks_url = _jwks_url()
    jwk_client = _get_jwk_client(jwks_url)
    signing_key = jwk_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["ES256", "RS256", "EdDSA"],
        audience="authenticated",
    )


def extract_bearer_token() -> str | None:
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header[7:].strip()
    return token or None


def resolve_authenticated_user():
    """Resolve and attach ``g.current_user`` from Bearer JWT or Flask-Login.

    Returns ``None`` on success (with ``g.current_user`` set), or a Flask
    ``(response, status)`` error tuple if authentication/authorization fails.
    """
    if getattr(g, "current_user", None) is not None:
        if not getattr(g.current_user, "is_active", True):
            return error_contract.error_response(
                code=error_contract.ACCOUNT_DEACTIVATED,
                message="This account has been deactivated. Contact an administrator.",
                status=403,
            )
        return None

    token = extract_bearer_token()
    if token is not None:
        try:
            claims = verify_supabase_jwt(token)
        except Exception:
            return error_contract.error_response(
                code=error_contract.AUTH_REQUIRED,
                message="Invalid or expired authentication token.",
                status=401,
            )
        user_id = claims.get("sub")
        if not user_id:
            return error_contract.error_response(
                code=error_contract.AUTH_REQUIRED,
                message="Token missing subject claim.",
                status=401,
            )
        profile = db.session.get(UserProfile, str(user_id))
        if profile is None:
            meta = claims.get("user_metadata") or {}
            email = (claims.get("email") or "").strip().lower() or f"{user_id}@pending.local"
            full_name = (meta.get("full_name") or "").strip() if isinstance(meta, dict) else ""
            profile = UserProfile(
                id=str(user_id),
                email=email,
                full_name=full_name,
                role="viewer",
                is_active=True,
            )
            db.session.add(profile)
            db.session.commit()
        if not profile.is_active:
            return error_contract.error_response(
                code=error_contract.ACCOUNT_DEACTIVATED,
                message="This account has been deactivated. Contact an administrator.",
                status=403,
            )
        g.current_user = AuthenticatedUser(
            id=str(profile.id),
            email=profile.email,
            full_name=profile.full_name or profile.email,
            role=profile.role,
            is_active=bool(profile.is_active),
        )
        return None

    # Fallback for legacy/test Flask-Login session cookies (AdminUser) in test mode only.
    from flask import current_app
    import sys
    is_test_mode = (
        current_app.config.get("TESTING", False)
        or os.environ.get("TESTING", "").strip().lower() in ("1", "true", "yes")
        or "pytest" in sys.modules
    )
    if is_test_mode:
        from flask_login import current_user
        try:
            is_auth = getattr(current_user, "is_authenticated", False)
        except Exception:
            is_auth = False
        if is_auth:
            role = getattr(current_user, "role", "admin")
            email = getattr(current_user, "email", None) or getattr(current_user, "username", "admin")
            g.current_user = AuthenticatedUser(
                id=str(current_user.get_id()),
                email=email,
                full_name=getattr(current_user, "full_name", email),
                role=role,
                is_active=bool(getattr(current_user, "is_active", True)),
            )
            return None

    return error_contract.error_response(
        code=error_contract.AUTH_REQUIRED,
        message="Authentication required.",
        status=401,
    )


def require_role(*allowed_roles):
    """Decorator enforcing that ``g.current_user.role`` is in ``allowed_roles``."""
    allowed = set(allowed_roles)

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            err = resolve_authenticated_user()
            if err is not None:
                return err
            user = g.current_user
            if user.role not in allowed:
                return error_contract.error_response(
                    code=error_contract.FORBIDDEN,
                    message="You do not have permission to perform this action.",
                    status=403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def invite_supabase_user(email: str, full_name: str = "") -> dict:
    """Invite a staff user via Supabase Admin API using SUPABASE_SERVICE_ROLE_KEY."""
    base = _supabase_url()
    service_key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not base or not service_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured.")

    url = f"{base}/auth/v1/admin/invite"
    body = json.dumps({
        "email": email,
        "data": {"full_name": full_name},
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase invite failed ({exc.code}): {detail}") from exc


def delete_supabase_user(user_id: str) -> None:
    """Delete a user from Supabase Auth via Admin API (treats 404 as already deleted)."""
    base = _supabase_url()
    service_key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not base or not service_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured to delete users."
        )

    url = f"{base}/auth/v1/admin/users/{user_id}"
    req = urllib.request.Request(
        url,
        method="DELETE",
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15):
            return
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase user deletion failed ({exc.code}): {detail}") from exc
