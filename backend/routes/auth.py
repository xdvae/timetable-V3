"""Domain routes: auth."""
from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func

from backend import errors as error_contract
from backend import api_routes as api_facade
from backend.auth import VALID_ROLES, require_role
from backend.helpers import StaleVersionError, parse_uuid_or_none
from backend.models import (
    AdminUser,
    Config,
    Enrollment,
    Faculty,
    LabGroup,
    Program,
    Room,
    ScheduledClass,
    Section,
    SolverRun,
    Subject,
    TeachingAssignment,
    UserProfile,
    db,
)
from backend.routes.common import (
    ApiError,
    TIMETABLE_VIEWS,
    _assignment_json,
    _cell_json,
    _config_json,
    _data,
    _faculty_json,
    _faculty_load_map,
    _get_config,
    _lane_rows_json,
    _optional_int,
    _require_str,
    _required_int,
    _room_json,
    _scheduled_class_json,
    _section_json,
    _view_title_json,
    register_blueprint_error_handlers,
)
from flask_login import current_user, login_user, logout_user

auth_bp = Blueprint("auth", __name__, url_prefix="/api")
register_blueprint_error_handlers(auth_bp)


@auth_bp.route("/login", methods=["POST"])
def api_login():
    import os
    import sys
    from flask import current_app
    is_test_mode = (
        current_app.config.get("TESTING", False)
        or os.environ.get("TESTING", "").strip().lower() in ("1", "true", "yes")
        or "pytest" in sys.modules
    )
    if not is_test_mode:
        return error_contract.error_response(
            code=error_contract.AUTH_REQUIRED,
            message="Local password login is disabled. Sign in with Supabase Auth.",
            status=401,
        )
    # Legacy session login for automated tests only.
    if current_user.is_authenticated:
        return jsonify({"ok": True, "username": current_user.username,
                        "message": "Already signed in."})
    data = _data()
    username = (data.get("username") or "").strip() if isinstance(data.get("username"), str) \
        else data.get("username") or ""
    user = AdminUser.query.filter_by(username=username).first()
    if user and user.check_password(data.get("password", "")):
        login_user(user)
        next_page = request.args.get("next")
        # Literal React dashboard path: api_login must not depend on the
        # Jinja dashboard endpoint (retired in Phase 5B). "/" is both the
        # Flask dashboard URL and the React dashboard route.
        return jsonify({"ok": True, "username": user.username,
                        "redirect": next_page or "/"})
    # Phase 6Q: machine-readable code so the frontend can distinguish
    # bad credentials from other 401s (message unchanged).
    return error_contract.error_response(
        code=error_contract.INVALID_CREDENTIALS,
        message="Incorrect username or password.", status=401)


@auth_bp.route("/logout", methods=["POST"])
@require_role("admin", "coordinator", "viewer")
def api_logout():
    if getattr(current_user, "is_authenticated", False):
        logout_user()
    return jsonify({"ok": True, "message": "Logged out."})


@auth_bp.route("/me", methods=["GET"])
@auth_bp.route("/auth/me", methods=["GET"])
@require_role("admin", "coordinator", "viewer")
def api_me():
    user = g.current_user
    return jsonify({
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "is_active": user.is_active,
        "username": user.email,
        "offline": bool(current_app.config.get("OFFLINE")),
    })


@auth_bp.route("/change-password", methods=["POST"])
@require_role("admin", "coordinator")
def api_change_password():
    # Same three checks and messages as the Jinja change-password form.
    data = _data()
    current = data.get("current_password", "")
    new = data.get("new_password", "")
    confirm = data.get("confirm_password", "")
    if not hasattr(current_user, "check_password"):
        # Supabase-authenticated staff change their password through
        # Supabase Auth on the client; there is no local password here.
        raise ApiError("Passwords are managed by Supabase Auth. Use the "
                       "Change Password page while signed in.", 400,
                       code=error_contract.BAD_REQUEST)
    if not current_user.check_password(current):
        raise ApiError("Current password is incorrect.", 422,
                       {"current_password": "Current password is incorrect."})
    if len(new) < 8:
        raise ApiError("New password must be at least 8 characters.", 422,
                       {"new_password": "New password must be at least 8 characters."})
    if new != confirm:
        raise ApiError("New password and confirmation don't match.", 422,
                       {"confirm_password": "New password and confirmation don't match."})
    current_user.set_password(new)
    db.session.commit()
    return jsonify({"ok": True, "message": "Password changed."})


# ------------------------------------------------------------ staff (admin)
def _staff_json(profile: UserProfile):
    return {
        "id": str(profile.id),
        "email": profile.email,
        "full_name": profile.full_name,
        "role": profile.role,
        "is_active": bool(profile.is_active),
        "created_at": profile.created_at.isoformat() if profile.created_at else None,
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
    }


@auth_bp.route("/staff", methods=["GET"])
@require_role("admin")
def api_staff_list():
    profiles = UserProfile.query.order_by(UserProfile.email).all()
    return jsonify({"staff": [_staff_json(p) for p in profiles]})


@auth_bp.route("/staff/invite", methods=["POST"])
@require_role("admin")
def api_staff_invite():
    data = _data()
    email = (data.get("email") or "").strip().lower()
    full_name = (data.get("full_name") or "").strip()
    role = (data.get("role") or "viewer").strip().lower()
    if not email or "@" not in email:
        raise ApiError("Valid email is required.", 422, {"email": "Enter a valid email address."})
    if role not in VALID_ROLES:
        raise ApiError(f"Role must be one of: {', '.join(VALID_ROLES)}.", 422,
                       {"role": "Invalid role."})
    existing = UserProfile.query.filter_by(email=email).first()
    if existing is not None:
        raise ApiError("A staff member with this email already exists.", 422,
                       {"email": "Email already provisioned."})
    try:
        invited = api_facade.invite_supabase_user(email=email, full_name=full_name)
    except RuntimeError as exc:
        raise ApiError(str(exc), 502, code=error_contract.INTERNAL_ERROR)
    invited_id = (invited.get("id") or (invited.get("user") or {}).get("id"))
    if not invited_id:
        raise ApiError("Supabase invite did not return a user ID.", 502,
                       code=error_contract.INTERNAL_ERROR)
    profile = UserProfile(
        id=str(invited_id),
        email=email,
        full_name=full_name or email,
        role=role,
        is_active=True,
    )
    db.session.add(profile)
    db.session.commit()
    return jsonify({"ok": True, "user": _staff_json(profile)}), 201


@auth_bp.route("/staff/<user_id>/role", methods=["POST"])
@require_role("admin")
def api_staff_update_role(user_id):
    profile = db.session.get(UserProfile, str(user_id))
    if profile is None:
        raise ApiError("Staff user not found.", 404, code=error_contract.NOT_FOUND)
    data = _data()
    role = (data.get("role") or "").strip().lower()
    if role not in VALID_ROLES:
        raise ApiError(f"Role must be one of: {', '.join(VALID_ROLES)}.", 422,
                       {"role": "Invalid role."})
    profile.role = role
    db.session.commit()
    return jsonify({"ok": True, "user": _staff_json(profile)})


@auth_bp.route("/staff/<user_id>/status", methods=["POST"])
@require_role("admin")
def api_staff_update_status(user_id):
    profile = db.session.get(UserProfile, str(user_id))
    if profile is None:
        raise ApiError("Staff user not found.", 404, code=error_contract.NOT_FOUND)
    data = _data()
    if "is_active" not in data or not isinstance(data.get("is_active"), bool):
        raise ApiError("is_active boolean is required.", 422,
                       {"is_active": "Must be true or false."})
    if not data["is_active"] and str(profile.id) == str(g.current_user.id):
        raise ApiError("You cannot deactivate your own account.", 422,
                       {"is_active": "Cannot deactivate self."})
    profile.is_active = data["is_active"]
    db.session.commit()
    return jsonify({"ok": True, "user": _staff_json(profile)})


@auth_bp.route("/admin/users", methods=["GET"])
@require_role("admin")
def api_admin_users_list():
    profiles = (
        UserProfile.query
        .order_by(UserProfile.created_at.desc())
        .all()
    )
    return jsonify({"users": [_staff_json(p) for p in profiles]})


@auth_bp.route("/admin/users/<user_id>", methods=["PATCH"])
@require_role("admin")
def api_admin_users_update(user_id):
    profile = db.session.get(UserProfile, str(user_id))
    if profile is None:
        raise ApiError("Staff user not found.", 404, code=error_contract.NOT_FOUND)

    data = _data()
    new_role = profile.role
    new_active = bool(profile.is_active)

    if "role" in data:
        candidate_role = (data.get("role") or "").strip().lower()
        if candidate_role not in VALID_ROLES:
            raise ApiError(
                f"Role must be one of: {', '.join(VALID_ROLES)}.",
                422,
                {"role": "Invalid role."},
            )
        new_role = candidate_role

    if "is_active" in data:
        if not isinstance(data.get("is_active"), bool):
            raise ApiError(
                "is_active boolean is required.",
                422,
                {"is_active": "Must be true or false."},
            )
        new_active = data["is_active"]

    is_self = str(profile.id) == str(g.current_user.id)
    was_active_admin = (profile.role == "admin" and bool(profile.is_active))
    will_stay_active_admin = (new_role == "admin" and new_active)
    if is_self and was_active_admin and not will_stay_active_admin:
        active_admins = UserProfile.query.filter_by(role="admin", is_active=True).count()
        if active_admins <= 1:
            raise ApiError(
                "Cannot deactivate or demote the last active administrator.",
                422,
                {"role": "Last active admin cannot lose admin access."},
            )

    profile.role = new_role
    profile.is_active = new_active
    db.session.commit()
    return jsonify({"ok": True, "user": _staff_json(profile)})


@auth_bp.route("/admin/users/<user_id>", methods=["DELETE"])
@require_role("admin")
def api_admin_users_delete(user_id):
    import os
    from flask import current_app
    from backend.auth import delete_supabase_user

    profile = db.session.get(UserProfile, str(user_id))
    if profile is None:
        raise ApiError("Staff user not found.", 404, code=error_contract.NOT_FOUND)

    if str(profile.id) == str(g.current_user.id):
        raise ApiError(
            "You cannot delete your own account.",
            400,
            code=error_contract.BAD_REQUEST,
        )

    if profile.role == "admin" and bool(profile.is_active):
        active_admins = UserProfile.query.filter_by(role="admin", is_active=True).count()
        if active_admins <= 1:
            raise ApiError(
                "Cannot delete the last active administrator.",
                400,
                code=error_contract.BAD_REQUEST,
            )

    is_test_mode = bool(current_app.config.get("TESTING", False))
    if not is_test_mode:
        try:
            delete_supabase_user(str(profile.id))
        except RuntimeError as exc:
            raise ApiError(str(exc), 502, code=error_contract.INTERNAL_ERROR)

    for model in (Config, Faculty, TeachingAssignment, ScheduledClass, SolverRun):
        if hasattr(model, "updated_by"):
            model.query.filter_by(updated_by=str(profile.id)).update({"updated_by": None})
        if hasattr(model, "started_by"):
            model.query.filter_by(started_by=str(profile.id)).update({"started_by": None})

    db.session.delete(profile)
    db.session.commit()
    return jsonify({"deleted": True, "id": str(user_id)})

