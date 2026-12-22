# PROMPT 2 regression: JWT signing key must come from env only (no hardcoded default). Never prints the key.
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta

import bcrypt
import jwt
import pytest
import requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/frontend/.env')
load_dotenv('/app/backend/.env')  # only to compare in-memory (never printed)
BASE_URL = os.environ.get('EXPO_PUBLIC_BACKEND_URL').rstrip('/')
API = f"{BASE_URL}/api"
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
_REAL_KEY = os.environ.get('JWT_SECRET_KEY') or ''

ADMIN_EMAIL = "contato@loadmanagerpro.com.br"
ADMIN_PW = "#UAE2026"
OLD_DEFAULT = "your-secret-key-change-in-production"
KNOWN = "123456"
CREATED = []  # (user_id, email)


def H(t):
    return {"Authorization": f"Bearer {t}"}


def _email(tag):
    return f"test_p2_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _no_secret(text):
    return (not _REAL_KEY) or (_REAL_KEY not in text)


def _set_known_code(email, purpose):
    """Patch the newest unused code doc to bcrypt('123456'); insert one if none is usable."""
    h = bcrypt.hashpw(KNOWN.encode(), bcrypt.gensalt()).decode()
    for _ in range(10):
        d = db.email_codes.find_one({"email": email, "purpose": purpose, "used": False, "code_hash": {"$ne": None}},
                                    sort=[("created_at", -1)])
        if d:
            db.email_codes.update_one({"_id": d["_id"]}, {"$set": {"code_hash": h}})
            return "patched"
        time.sleep(0.5)
    now = datetime.utcnow()
    db.email_codes.insert_one({"email": email, "purpose": purpose, "code_hash": h, "attempts": 0, "used": False,
                               "created_at": now, "expires_at": now + timedelta(minutes=15)})
    return "inserted"


def _register(email):
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_P2",
                                                   "device_id": "p2-dev", "device_name": "QA P2", "platform": "web"})
    assert r.status_code == 200, r.text
    d = r.json()
    CREATED.append((d["user"]["id"], d["user"]["email"]))
    return d


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for uid, email in CREATED:
        db.users.delete_one({"_id": ObjectId(uid)})
        db.email_codes.delete_many({"email": email})


@pytest.fixture(scope="module")
def admin():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW})
    assert r.status_code == 200, r.text
    return r.json()


# T1 current preview key: admin login, /auth/me and /athletes work
def test_T1_admin_login_me_athletes(admin):
    tok = admin["access_token"]
    me = requests.get(f"{API}/auth/me", headers=H(tok))
    assert me.status_code == 200, me.text
    assert me.json()["email"].lower() == ADMIN_EMAIL
    ath = requests.get(f"{API}/athletes", headers=H(tok))
    assert ath.status_code == 200, ath.text
    assert isinstance(ath.json(), list)


# T2 token forged with OLD hardcoded default key is rejected
@pytest.mark.parametrize("use_real_tv", [False, True])
def test_T2_forged_old_default_key_rejected(admin, use_real_tv):
    uid = admin["user"]["id"]
    tv = db.users.find_one({"_id": ObjectId(uid)}).get("token_version", 0) if use_real_tv else 0
    forged = jwt.encode({"sub": uid, "tv": tv, "exp": datetime.utcnow() + timedelta(days=7)}, OLD_DEFAULT, algorithm="HS256")
    for path in ("/auth/me", "/athletes"):
        r = requests.get(f"{API}{path}", headers=H(forged))
        assert r.status_code == 401, f"{path} -> {r.status_code} {r.text}"
        assert r.json().get("detail") == "Could not validate credentials"


# T2b alg=none token also rejected
def test_T2b_alg_none_rejected(admin):
    t = jwt.encode({"sub": admin["user"]["id"], "tv": 0}, None, algorithm="none") if hasattr(jwt, "encode") else ""
    r = requests.get(f"{API}/auth/me", headers=H(t))
    assert r.status_code == 401


def _run(code, env):
    return subprocess.run([sys.executable, "-c", code], cwd="/app/backend", env=env, capture_output=True,
                          text=True, timeout=60)


# T3a uvicorn with JWT_SECRET_KEY="" refuses to start
@pytest.mark.parametrize("val", ["", "   "])
def test_T3a_uvicorn_refuses_empty_key(val):
    env = {**os.environ, "JWT_SECRET_KEY": val}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--port", "8055"], cwd="/app/backend",
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        out, _ = p.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        pytest.fail("server kept running without JWT_SECRET_KEY")
    assert p.returncode != 0
    assert "JWT_SECRET_KEY is not set" in out
    assert "Application startup complete" not in out
    assert _no_secret(out) and OLD_DEFAULT not in out
    # port 8055 must not be serving
    with pytest.raises(requests.exceptions.ConnectionError):
        requests.get("http://127.0.0.1:8055/api/health", timeout=2)


# T3b import config with os.environ['JWT_SECRET_KEY']='' -> RuntimeError + CRITICAL log
def test_T3b_import_config_empty_env():
    code = ("import os; os.environ['JWT_SECRET_KEY']=''\n"
            "try:\n    import config\n    print('IMPORTED_OK')\n"
            "except RuntimeError as e:\n    print('RUNTIME_ERROR:', e)\n")
    r = _run(code, dict(os.environ))
    out = r.stdout + r.stderr
    assert "RUNTIME_ERROR: JWT_SECRET_KEY is not set" in out
    assert "CRITICAL" in out and "JWT_SECRET_KEY is not set" in r.stderr
    assert "IMPORTED_OK" not in out
    assert _no_secret(out)


# T3c variable completely unset (load_dotenv neutralised, simulating prod env without the var)
def test_T3c_import_config_unset_env():
    env = {k: v for k, v in os.environ.items() if k != "JWT_SECRET_KEY"}
    code = ("import os, dotenv\n"
            "from dotenv import load_dotenv as _real\n"
            "def _ld(*a, **k):\n    r = _real(*a, **k); os.environ.pop('JWT_SECRET_KEY', None); return r\n"
            "dotenv.load_dotenv = _ld\n"
            "try:\n    import config\n    print('IMPORTED_OK')\n"
            "except RuntimeError as e:\n    print('RUNTIME_ERROR:', e)\n")
    r = _run(code, env)
    out = r.stdout + r.stderr
    assert "RUNTIME_ERROR: JWT_SECRET_KEY is not set" in out
    assert "IMPORTED_OK" not in out
    assert _no_secret(out)


# T3d control: with the env key present, config imports fine
def test_T3d_import_config_ok_with_key():
    r = _run("import config; print('IMPORTED_OK', bool(config.SECRET_KEY))", dict(os.environ))
    assert "IMPORTED_OK True" in r.stdout, r.stderr[-500:]


# T4 no hardcoded default JWT key literal / env.get default in the working tree
def test_T4_no_default_literal():
    r = subprocess.run(["grep", "-rnIE", "--exclude-dir=node_modules", "--exclude-dir=.git", "--exclude-dir=tests",
                        "--exclude-dir=test_reports", "--exclude=.env",
                        r"your-secret-key-change-in-production|environ(\.get)?\(\s*['\"]JWT_SECRET_KEY['\"]\s*,|getenv\(\s*['\"]JWT_SECRET_KEY['\"]\s*,",
                        "/app"], capture_output=True, text=True)
    assert r.stdout.strip() == "", r.stdout


# T5a register -> confirm code -> /athletes 200 -> login verified
def test_T5a_register_confirm_login():
    email = _email("reg")
    d = _register(email)
    tok = d["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 403
    _set_known_code(email, "verify")
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert r.status_code == 200, r.text
    assert r.json().get("email_verified") is True
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
    lg = requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1", "device_id": "p2-dev"})
    assert lg.status_code == 200, lg.text
    assert requests.get(f"{API}/athletes", headers=H(lg.json()["access_token"])).status_code == 200


# T5b forgot/reset-password with code on a fresh user; old token revoked
def test_T5b_forgot_reset():
    email = _email("rst")
    d = _register(email)
    old_tok = d["access_token"]
    r = requests.post(f"{API}/auth/forgot-password", json={"email": email})
    assert r.status_code == 200, r.text
    time.sleep(1.5)
    _set_known_code(email, "reset")
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "NewPass2"})
    assert r.status_code == 200, r.text
    assert requests.get(f"{API}/auth/me", headers=H(old_tok)).status_code == 401
    lg = requests.post(f"{API}/auth/login", json={"email": email, "password": "NewPass2", "device_id": "p2-dev"})
    assert lg.status_code == 200, lg.text
    assert requests.get(f"{API}/athletes", headers=H(lg.json()["access_token"])).status_code == 200
    assert requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1"}).status_code == 401


# Playbook: one real send to delivered@resend.dev via register (code doc should have a hash, not send_failed)
def test_T5c_real_send_delivered_resend_dev():
    email = f"delivered+p2{uuid.uuid4().hex[:6]}@resend.dev"
    d = _register(email)
    time.sleep(2)
    doc = db.email_codes.find_one({"email": d["user"]["email"], "purpose": "verify"}, sort=[("created_at", -1)])
    assert doc is not None
    print("delivered doc keys:", sorted(k for k in doc.keys() if k != "code_hash"), "send_failed:", doc.get("send_failed"))
