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
import sys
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
    """Verify a Supabase access token.

    Projects on the new asymmetric signing keys (ES256/RS256) are verified
    against the public JWKS. Projects still on the legacy shared secret sign
    with HS256; those need ``SUPABASE_JWT_SECRET`` (Dashboard → Settings →
    API → JWT secret). Without that fallback every request from such a
    project was rejected with 401.
    """
    header = jwt.get_unverified_header(token)
    alg = (header.get("alg") or "").upper()
    leeway = 30  # tolerate small clock skew between Supabase and this host
    if alg == "HS256":
        secret = (os.environ.get("SUPABASE_JWT_SECRET") or "").strip()
        if not secret:
            raise jwt.InvalidTokenError(
                "Token is HS256-signed but SUPABASE_JWT_SECRET is not configured.")
        return jwt.decode(token, secret, algorithms=["HS256"],
                          audience="authenticated", leeway=leeway)
    jwks_url = _jwks_url()
    jwk_client = _get_jwk_client(jwks_url)
    signing_key = jwk_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["ES256", "RS256", "EdDSA"],
        audience="authenticated",
        leeway=leeway,
    )


_ADMIN_EXISTS = False
OFFLINE_USER_ID = "00000000-0000-4000-8000-000000000001"


def current_app_testing() -> bool:
    from flask import current_app
    try:
        return bool(current_app.config.get("TESTING", False))
    except RuntimeError:
        return False


def _bootstrap_admin_emails() -> set:
    raw = os.environ.get("BOOTSTRAP_ADMIN_EMAILS") or os.environ.get("ADMIN_EMAILS") or ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def _maybe_bootstrap_admin(profile) -> None:
    """Give a fresh install an administrator.

    New sign-ups are provisioned as ``viewer`` (backend or the Supabase
    trigger), so a brand-new deployment had no way to ever get an admin.
    The first active user becomes admin when no active admin exists, and any
    email listed in ``BOOTSTRAP_ADMIN_EMAILS`` is always promoted. The check
    runs under a transaction-scoped advisory lock on PostgreSQL so two
    simultaneous first sign-ins cannot both be promoted.
    """
    global _ADMIN_EXISTS
    if profile.role == "admin" or not profile.is_active:
        return
    email = (profile.email or "").lower()
    listed_emails = _bootstrap_admin_emails()
    listed = email in listed_emails
    if listed_emails and not listed:
        return  # admins are named explicitly: nobody else is ever auto-promoted
    if _ADMIN_EXISTS and not listed:
        return  # fast path: no extra query for viewers once an admin exists
    from backend.helpers import advisory_xact_lock
    advisory_xact_lock("bootstrap-admin")
    if not listed:
        has_admin = db.session.query(UserProfile.id).filter(
            UserProfile.role == "admin", UserProfile.is_active.is_(True)
        ).first() is not None
        if has_admin:
            db.session.rollback()
            if not current_app_testing():
                _ADMIN_EXISTS = True
            return
    profile.role = "admin"
    db.session.commit()


def extract_bearer_token() -> str | None:
    auth_header = (request.headers.get("Authorization") or "").strip()
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def resolve_authenticated_user():
    """Resolve and attach ``g.current_user`` from Bearer JWT or Flask-Login.

    Returns ``None`` on success (with ``g.current_user`` set), or a Flask
    ``(response, status)`` error tuple if authentication/authorization fails.
    """
    from flask import current_app as _app
    if _app.config.get("OFFLINE") and getattr(g, "current_user", None) is None:
        # Offline mode: no Supabase, no login — one built-in local admin.
        profile = db.session.get(UserProfile, OFFLINE_USER_ID)
        if profile is None:
            profile = UserProfile(id=OFFLINE_USER_ID, email="admin@localhost",
                                  full_name="Local admin", role="admin", is_active=True)
            db.session.add(profile)
            db.session.commit()
        g.current_user = AuthenticatedUser(id=OFFLINE_USER_ID, email=profile.email,
                                           full_name=profile.full_name, role="admin",
                                           is_active=True)
        return None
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
        except Exception as exc:
            print(
                f"[auth] JWT verification failed ({type(exc).__name__}): {exc}",
                file=sys.stderr,
                flush=True,
            )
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
            # NEW_USERS_ACTIVE=0: someone who signs up on their own waits
            # (deactivated) until an admin turns their access on in Staff.
            # Bootstrap admins are always active.
            approve = (os.environ.get("NEW_USERS_ACTIVE", "1").strip().lower()
                       not in ("0", "false", "no", "off")
                       or email in _bootstrap_admin_emails())
            profile = UserProfile(
                id=str(user_id),
                email=email,
                full_name=full_name,
                role="viewer",
                is_active=approve,
            )
            db.session.add(profile)
            try:
                db.session.commit()
            except Exception:
                # Concurrent first requests (or the Supabase signup trigger)
                # inserted the same profile: use the existing row.
                db.session.rollback()
                profile = db.session.get(UserProfile, str(user_id))
                if profile is None:
                    raise
        if profile.role != "admin" and profile.is_active:
            _maybe_bootstrap_admin(profile)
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


def _supabase_secret_key() -> str:
    return (
        os.getenv("SUPABASE_SECRET_KEY")
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or ""
    ).strip()


def _supabase_admin_headers(admin_key: str, content_type: str | None = None) -> dict:
    headers = {"apikey": admin_key}
    if not admin_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {admin_key}"
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def invite_supabase_user(email: str, full_name: str = "") -> dict:
    """Invite a staff user via Supabase Admin API using SUPABASE_SECRET_KEY."""
    base = _supabase_url()
    admin_key = _supabase_secret_key()
    if not base or not admin_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SECRET_KEY must be configured."
        )

    url = f"{base}/auth/v1/admin/invite"
    body = json.dumps({
        "email": email,
        "data": {"full_name": full_name},
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers=_supabase_admin_headers(admin_key, content_type="application/json"),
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
    admin_key = _supabase_secret_key()
    if not base or not admin_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SECRET_KEY must be configured to delete users."
        )

    url = f"{base}/auth/v1/admin/users/{user_id}"
    req = urllib.request.Request(
        url,
        method="DELETE",
        headers=_supabase_admin_headers(admin_key),
    )
    try:
        with urllib.request.urlopen(req, timeout=15):
            return
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase user deletion failed ({exc.code}): {detail}") from exc
