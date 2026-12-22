# Email verification codes / password reset / session invalidation tests (LoadManager Pro PROMPT 1) - B1..B10
import os
import time
import uuid
from datetime import datetime, timedelta

import bcrypt
import pytest
import requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/frontend/.env')
load_dotenv('/app/backend/.env')
BASE_URL = os.environ.get('EXPO_PUBLIC_BACKEND_URL').rstrip('/')
API = f"{BASE_URL}/api"
_mc = MongoClient(os.environ.get('MONGO_URL'))
db = _mc[os.environ.get('DB_NAME')]

ADMIN_EMAIL = "contato@loadmanagerpro.com.br"
ADMIN_PW = "#UAE2026"
KNOWN = "123456"
CREATED_USERS = []  # (user_id, email)
EXTRA_CODE_EMAILS = []  # non-existent emails that got code docs


def _email(tag):
    return f"test_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _hash(code):
    return bcrypt.hashpw(code.encode(), bcrypt.gensalt()).decode()


def _register(tag, device="dev-A", email=None):
    email = email or _email(tag)
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_User",
                                                   "device_id": device, "device_name": "QA A", "platform": "web"})
    assert r.status_code == 200, r.text
    d = r.json()
    CREATED_USERS.append((d["user"]["id"], email))
    return email, d


def _set_known(email, purpose, **extra):
    doc = db.email_codes.find_one({"email": email, "purpose": purpose, "used": False, "code_hash": {"$ne": None}},
                                  sort=[("created_at", -1)])
    assert doc, "no active code doc"
    db.email_codes.update_one({"_id": doc["_id"]}, {"$set": {"code_hash": _hash(KNOWN), **extra}})
    return doc["_id"]


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for uid, email in CREATED_USERS:
        db.users.delete_one({"_id": ObjectId(uid)})
        db.email_codes.delete_many({"email": email})
    for email in EXTRA_CODE_EMAILS:
        if not db.users.find_one({"email": email}):
            db.email_codes.delete_many({"email": email})


# B1 register gate
def test_B1_register_unverified_blocked():
    email, d = _register("reg")
    assert d["access_token"] and d["user"]["email_verified"] is False
    r = requests.get(f"{API}/athletes", headers=H(d["access_token"]))
    assert r.status_code == 403 and r.json()["detail"] == "EMAIL_NOT_VERIFIED"
    me = requests.get(f"{API}/auth/me", headers=H(d["access_token"]))
    assert me.status_code == 200 and me.json()["email_verified"] is False and me.json()["email"] == email
    doc = db.email_codes.find_one({"email": email, "purpose": "verify"})
    assert doc and doc["code_hash"].startswith("$2") and "code" not in doc


# B2 confirm wrong/right
def test_B2_confirm_wrong_then_right():
    email, d = _register("conf")
    tok = d["access_token"]
    _set_known(email, "verify")
    r = requests.post(f"{API}/auth/confirm-email", json={"code": "000000"}, headers=H(tok))
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE"
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert r.status_code == 200 and r.json()["email_verified"] is True
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
    assert db.users.find_one({"email": email})["email_verified"] is True


# B3 reuse / expired / 5 attempts
def test_B3_reuse_expired_attempts():
    email, d = _register("reuse")
    tok = d["access_token"]
    _set_known(email, "verify")
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok)).status_code == 200
    db.users.update_one({"email": email}, {"$set": {"email_verified": False}})
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE", "reused"
    # expired
    email2, d2 = _register("exp")
    _set_known(email2, "verify", expires_at=datetime.utcnow() - timedelta(minutes=1))
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(d2["access_token"]))
    assert r.status_code == 400, "expired"
    # 5 wrong attempts
    email3, d3 = _register("att")
    oid = _set_known(email3, "verify")
    for _ in range(5):
        assert requests.post(f"{API}/auth/confirm-email", json={"code": "999999"},
                             headers=H(d3["access_token"])).status_code == 400
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(d3["access_token"]))
    assert r.status_code == 400, "after 5 wrong"
    doc = db.email_codes.find_one({"_id": oid})
    assert doc["used"] is True and doc["attempts"] == 5


# B4 cooldown + hourly limit
def test_B4_cooldown_and_hourly():
    email, d = _register("rl")
    tok = d["access_token"]
    assert requests.post(f"{API}/auth/send-verification-code").status_code in (401, 403)
    r = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
    assert r.status_code == 429 and r.json()["detail"] == "TOO_MANY_REQUESTS"
    statuses = []
    for _ in range(4):
        db.email_codes.update_many({"email": email}, {"$set": {"created_at": datetime.utcnow() - timedelta(minutes=2)}})
        rr = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
        statuses.append((rr.status_code, rr.json().get("detail")))
    print("B4 sends:", statuses)
    assert all(x != "TOO_MANY_REQUESTS" for _, x in statuses), statuses
    assert db.email_codes.count_documents({"email": email, "purpose": "verify"}) == 5
    db.email_codes.update_many({"email": email}, {"$set": {"created_at": datetime.utcnow() - timedelta(minutes=2)}})
    r = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
    assert r.status_code == 429 and r.json()["detail"] == "TOO_MANY_REQUESTS"
    assert db.email_codes.count_documents({"email": email, "purpose": "verify", "used": False}) == 1


# B5 legacy endpoint removed
def test_B5_verify_email_removed():
    r = requests.post(f"{API}/auth/verify-email", json={"email": "x@lmp-qa-invalid.com"})
    assert r.status_code == 404, r.status_code


# B6 forgot-password: no enumeration, even after provider limit
def test_B6_forgot_identical_under_provider_limit():
    results = []
    for i in range(8):
        existing, _ = _register(f"fp{i}")
        unknown = _email(f"nobody{i}")
        EXTRA_CODE_EMAILS.append(unknown)
        t0 = time.time()
        a = requests.post(f"{API}/auth/forgot-password", json={"email": existing, "subject": "x", "html": "<i>", "to": "a@b.c"})
        ta = time.time() - t0
        t0 = time.time()
        b = requests.post(f"{API}/auth/forgot-password", json={"email": unknown})
        tb = time.time() - t0
        results.append((a.status_code, b.status_code, round(ta, 2), round(tb, 2)))
        assert a.status_code == b.status_code == 200, (i, a.text, b.text)
        assert a.json() == b.json() == {"message": "IF_ACCOUNT_EXISTS_CODE_SENT"}
    print("B6 (existing, unknown, t_existing, t_unknown):", results)
    # app's own per-email limit applies equally to both (60s cooldown)
    a2 = requests.post(f"{API}/auth/forgot-password", json={"email": existing})
    b2 = requests.post(f"{API}/auth/forgot-password", json={"email": unknown})
    assert a2.status_code == b2.status_code == 429
    assert a2.json() == b2.json() == {"detail": "TOO_MANY_REQUESTS"}


# B7 reset-password + session invalidation
def test_B7_reset_flow_invalidates_sessions():
    email, d = _register("rs", device="dev-A")
    tok_a = d["access_token"]
    l2 = requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1", "device_id": "dev-B",
                                                 "device_name": "QA B", "platform": "web"})
    assert l2.status_code == 200
    tok_b = l2.json()["access_token"]
    assert requests.post(f"{API}/auth/forgot-password", json={"email": email}).status_code == 200
    assert requests.post(f"{API}/auth/reset-password", json={"email": email, "new_password": "NewPass1"}).status_code == 422
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": "000000", "new_password": "NewPass1"})
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE"
    _set_known(email, "reset")
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "NewPass1"})
    assert r.status_code == 200, r.text
    assert requests.get(f"{API}/auth/me", headers=H(tok_b)).status_code == 401
    assert requests.get(f"{API}/auth/me", headers=H(tok_a)).status_code == 401
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "Other12"})
    assert r.status_code == 400, "reused reset code"
    assert requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1"}).status_code == 401
    ok = requests.post(f"{API}/auth/login", json={"email": email, "password": "NewPass1", "device_id": "dev-A"})
    assert ok.status_code == 200 and ok.json()["user"]["email_verified"] is True
    assert requests.get(f"{API}/auth/me", headers=H(ok.json()["access_token"])).status_code == 200
    assert db.users.find_one({"email": email})["token_version"] == 1


# B8 legacy user without email_verified
def test_B8_legacy_user_blocked_until_confirm():
    email = _email("legacy")
    res = db.users.insert_one({"email": email, "name": "TEST_Legacy", "created_at": datetime.utcnow(),
                               "hashed_password": _hash("Legacy1"), "registered_devices": []})
    CREATED_USERS.append((str(res.inserted_id), email))
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": "Legacy1"})
    assert r.status_code == 200 and r.json()["user"]["email_verified"] is False
    tok = r.json()["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 403
    assert requests.get(f"{API}/auth/me", headers=H(tok)).status_code == 200
    s = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
    assert s.status_code in (200, 422, 429, 502, 503), s.text  # code doc created before provider send
    _set_known(email, "verify")
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok)).status_code == 200
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200


# B9 admin
def test_B9_admin_login_and_new_device():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW})
    assert r.status_code == 200 and r.json()["user"]["email_verified"] is True
    assert requests.get(f"{API}/athletes", headers=H(r.json()["access_token"])).status_code == 200
    dev = f"qa-dev-{uuid.uuid4().hex[:6]}"
    r2 = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW, "device_id": dev,
                                                 "device_name": "QA Device", "platform": "web"})
    assert r2.status_code == 200
    tok = r2.json()["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
    assert requests.delete(f"{API}/auth/devices/{dev}", headers=H(tok)).status_code == 200
    devs = requests.get(f"{API}/auth/devices", headers=H(tok)).json()["devices"]
    assert all(x["device_id"] != dev for x in devs)


# B10 templates + extra fields ignored + delivered@resend.dev
def test_B10_templates_and_extra_fields():
    import sys
    sys.path.insert(0, '/app/backend')
    from emailer import code_email, password_changed_email, new_device_email
    for subj, html in [code_email("A", "123456", "verify"), code_email("A", "123456", "reset"),
                       password_changed_email("A"), new_device_email("A", "D", "web")]:
        low = html.lower()
        assert "href" not in low and "src=" not in low and "<form" not in low and "<input" not in low
        assert "LoadManager Pro" in html and "LoadManager Pro" in subj
    email = f"delivered+lmpqa{uuid.uuid4().hex[:6]}@resend.dev"
    _, d = _register("deliv", email=email)
    tok = d["access_token"]
    _set_known(email, "verify")
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN, "to": "evil@x.com", "subject": "s", "html": "<b>"},
                      headers=H(tok))
    assert r.status_code == 200 and r.json()["email"] == email
    # forgot-password with injected to/subject/html: code doc only for the real email
    evil = f"evil_{uuid.uuid4().hex[:6]}@lmp-qa-invalid.com"
    r = requests.post(f"{API}/auth/forgot-password", json={"email": email, "to": [evil], "subject": "x", "html": "<a href='x'>"})
    assert r.status_code == 200
    assert db.email_codes.count_documents({"email": evil}) == 0
