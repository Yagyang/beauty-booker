# auth_basic.py
from functools import wraps
from flask import session, redirect, url_for, request

# called from app.py
def init_auth(app):
    # nothing special here, but you could tune session lifetime etc.
    app.permanent_session_lifetime = 60 * 60 * 8  # 8 hours (seconds)

def is_admin():
    return bool(session.get("is_admin", False))

def login_admin(username: str, password: str) -> bool:
    # these are set in .env and read in app.py (already done there)
    import os
    ok = (
        username == os.getenv("ADMIN_USERNAME", "") and
        password == os.getenv("ADMIN_PASSWORD", "")
    )
    if ok:
        session["is_admin"] = True
    return ok

def logout_admin():
    session.pop("is_admin", None)

def require_admin(viewfunc):
    @wraps(viewfunc)
    def wrapper(*args, **kwargs):
        if not is_admin():
            # always return a response (redirect) when not logged in
            return redirect(url_for("admin_login", next=request.path))
        return viewfunc(*args, **kwargs)
    return wrapper
