# -*- coding: utf-8 -*-
"""SLIDORA: announcement popup, article and admin panel. Content is stored in data/."""
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, jsonify, redirect, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("SLIDORA_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
CONTENT = DATA / "content.json"
ADMIN = DATA / "admin.json"
PWFILE = DATA / "ADMIN_PASSWORD.txt"
LOCK = threading.Lock()
FAILS = {}

bp = Blueprint("slidora", __name__)


def _write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_content():
    src = CONTENT if CONTENT.exists() else ROOT / "default_content.json"
    return json.loads(src.read_text(encoding="utf-8"))


def secret_key():
    p = DATA / "secret.key"
    if not p.exists():
        p.write_text(secrets.token_hex(32))
    return p.read_text().strip()


def init_admin():
    """Create the admin password on first run (never a fixed, guessable default)."""
    if ADMIN.exists():
        return
    pw = os.environ.get("SLIDORA_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
    _write(ADMIN, {"hash": generate_password_hash(pw)})
    if not os.environ.get("SLIDORA_ADMIN_PASSWORD"):
        PWFILE.write_text(pw + "\n")
        print(f"\n  ADMIN PASSWORD: {pw}\n  (saved in {PWFILE})\n", flush=True)


def logged_in():
    if not session.get("admin"):
        return False
    # a password change logs out every other session
    return session.get("pv") == json.loads(ADMIN.read_text())["hash"][-16:]


def guard():
    if not logged_in():
        return jsonify(error="Please log in again."), 401
    if request.headers.get("X-CSRF") != session.get("csrf"):
        return jsonify(error="Security token mismatch. Reload the page."), 403
    return None


@bp.get("/api/announcement")
def announcement():
    r = jsonify(load_content())
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.get("/static/<path:name>")
def static_files(name):
    return send_from_directory(ROOT / "static", name, max_age=3600)


@bp.get("/article")
def article():
    return redirect("/#article")


@bp.get("/admin")
def admin_page():
    return send_from_directory(ROOT / "static", "admin.html", max_age=0)


@bp.get("/api/admin/me")
def me():
    return jsonify(logged_in=logged_in(), csrf=session.get("csrf", ""))


@bp.post("/api/admin/login")
def login():
    ip = request.remote_addr or "?"
    n, since = FAILS.get(ip, (0, 0))
    if time.time() - since > 300:
        n = 0
    if n >= 5:
        return jsonify(error="Too many wrong attempts. Wait 5 minutes."), 429
    pw = str((request.get_json(silent=True) or {}).get("password", ""))
    h = json.loads(ADMIN.read_text())["hash"]
    if not check_password_hash(h, pw):
        FAILS[ip] = (n + 1, time.time())
        return jsonify(error="Wrong password."), 401
    FAILS.pop(ip, None)
    session.clear()
    session.update(admin=True, pv=h[-16:], csrf=secrets.token_hex(16))
    return jsonify(ok=True, csrf=session["csrf"])


@bp.post("/api/admin/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@bp.post("/api/admin/content")
def save_content():
    bad = guard()
    if bad:
        return bad
    d = request.get_json(silent=True) or {}
    with LOCK:
        c = load_content()
        for key, limit in (("title", 200), ("subtitle", 300), ("article", 20000), ("signature", 200)):
            if key in d:
                c[key] = str(d[key])[:limit]
        if "popup_enabled" in d:
            c["popup_enabled"] = bool(d["popup_enabled"])
        _write(CONTENT, c)
    return jsonify(ok=True)


@bp.post("/api/admin/update")
def add_update():
    bad = guard()
    if bad:
        return bad
    d = request.get_json(silent=True) or {}
    title = str(d.get("title", "")).strip()[:200]
    if not title:
        return jsonify(error="Write a title."), 400
    with LOCK:
        c = load_content()
        c.setdefault("updates", []).insert(0, {
            "id": uuid.uuid4().hex[:10], "title": title,
            "body": str(d.get("body", ""))[:5000], "date": time.strftime("%d %b %Y")})
        _write(CONTENT, c)
    return jsonify(ok=True)


@bp.delete("/api/admin/update/<uid>")
def del_update(uid):
    bad = guard()
    if bad:
        return bad
    with LOCK:
        c = load_content()
        c["updates"] = [u for u in c.get("updates", []) if u["id"] != uid]
        _write(CONTENT, c)
    return jsonify(ok=True)


@bp.post("/api/admin/password")
def change_password():
    bad = guard()
    if bad:
        return bad
    d = request.get_json(silent=True) or {}
    new = str(d.get("new", ""))
    h = json.loads(ADMIN.read_text())["hash"]
    if not check_password_hash(h, str(d.get("old", ""))):
        return jsonify(error="Old password is wrong."), 400
    if len(new) < 8:
        return jsonify(error="New password needs at least 8 characters."), 400
    h = generate_password_hash(new)
    _write(ADMIN, {"hash": h})
    PWFILE.unlink(missing_ok=True)
    session["pv"] = h[-16:]
    return jsonify(ok=True)
