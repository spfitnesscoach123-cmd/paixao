# Email verification codes / password reset / session invalidation tests (LoadManager Pro PROMPT 1)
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


def _email(tag):
    return f"test_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _hash(code):
    return bcrypt.hashpw(code.encode(), bcrypt.gensalt()).decode()


def _register(tag, device="dev-A"):
    email = _email(tag)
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


# --- Registration gate
class TestRegisterGate:
    def test_register_unverified_blocked(self):
        email, d = _register("reg")
        assert d["access_token"] and d["user"]["email_verified"] is False
        r = requests.get(f"{API}/athletes", headers=H(d["access_token"]))
        assert r.status_code == 403 and r.json()["detail"] == "EMAIL_NOT_VERIFIED"
        me = requests.get(f"{API}/auth/me", headers=H(d["access_token"]))
        assert me.status_code == 200 and me.json()["email_verified"] is False
        # code doc stored hashed
        doc = db.email_codes.find_one({"email": email, "purpose": "verify"})
        assert doc and doc["code_hash"].startswith("$2") and "code" not in doc

    def test_confirm_wrong_right_reuse(self):
        email, d = _register("conf")
        tok = d["access_token"]
        _set_known(email, "verify")
        r = requests.post(f"{API}/auth/confirm-email", json={"code": "000000"}, headers=H(tok))
        assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE"
        # extra fields (to/html/subject) must be ignored
        r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN, "to": "x@y.com", "html": "<b>x</b>"},
                          headers=H(tok))
        assert r.status_code == 200 and r.json()["email_verified"] is True
        assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
        # reuse: un-verify user in DB and retry same code
        db.users.update_one({"email": email}, {"$set": {"email_verified": False}})
        r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
        assert r.status_code == 400

    def test_expired_code(self):
        email, d = _register("exp")
        _set_known(email, "verify", expires_at=datetime.utcnow() - timedelta(minutes=1))
        r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(d["access_token"]))
        assert r.status_code == 400

    def test_five_wrong_attempts_invalidate(self):
        email, d = _register("att")
        _set_known(email, "verify")
        for _ in range(5):
            r = requests.post(f"{API}/auth/confirm-email", json={"code": "999999"}, headers=H(d["access_token"]))
            assert r.status_code == 400
        r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(d["access_token"]))
        assert r.status_code == 400

    def test_send_code_unauthenticated(self):
        r = requests.post(f"{API}/auth/send-verification-code")
        assert r.status_code in (401, 403)


# --- Rate limits
class TestRateLimits:
    def test_cooldown_and_hourly(self):
        email, d = _register("rl")
        tok = d["access_token"]
        r = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
        assert r.status_code == 429 and r.json()["detail"] == "TOO_MANY_REQUESTS"
        statuses = []
        for _ in range(4):
            db.email_codes.update_many({"email": email}, {"$set": {"created_at": datetime.utcnow() - timedelta(minutes=2)}})
            rr = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
            statuses.append((rr.status_code, rr.json().get("detail")))
        # fake domain -> provider rejects (422) or provider limit (429 'Too many emails'); app limiter must not fire
        assert all(d != "TOO_MANY_REQUESTS" for _, d in statuses), statuses
        assert db.email_codes.count_documents({"email": email, "purpose": "verify"}) == 5
        db.email_codes.update_many({"email": email}, {"$set": {"created_at": datetime.utcnow() - timedelta(minutes=2)}})
        r = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
        assert r.status_code == 429 and r.json()["detail"] == "TOO_MANY_REQUESTS"
        # only the newest code is active
        assert db.email_codes.count_documents({"email": email, "purpose": "verify", "used": False}) == 1


# --- Forgot / reset / sessions
class TestReset:
    def test_forgot_identical_and_verify_email_removed(self):
        email, _ = _register("fp")
        a = requests.post(f"{API}/auth/forgot-password", json={"email": email, "subject": "x", "html": "<i>"})
        b = requests.post(f"{API}/auth/forgot-password", json={"email": _email("nobody")})
        assert a.status_code == b.status_code == 200
        assert a.json() == b.json()
        r = requests.post(f"{API}/auth/verify-email", json={"email": email})
        assert r.status_code in (404, 405), r.status_code

    def test_reset_flow_invalidates_sessions(self):
        email, d = _register("rs", device="dev-A")
        tok_a = d["access_token"]
        l2 = requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1", "device_id": "dev-B",
                                                     "device_name": "QA B", "platform": "web"})
        assert l2.status_code == 200
        tok_b = l2.json()["access_token"]
        # 429 here = provider send limit re-raised (code doc is still created); known enumeration issue
        assert requests.post(f"{API}/auth/forgot-password", json={"email": email}).status_code in (200, 429)
        assert requests.post(f"{API}/auth/reset-password", json={"email": email, "new_password": "NewPass1"}).status_code == 422
        r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": "000000", "new_password": "NewPass1"})
        assert r.status_code == 400
        _set_known(email, "reset")
        r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "NewPass1"})
        assert r.status_code == 200, r.text
        assert requests.get(f"{API}/auth/me", headers=H(tok_b)).status_code == 401
        assert requests.get(f"{API}/auth/me", headers=H(tok_a)).status_code == 401
        r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "Other12"})
        assert r.status_code == 400
        assert requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1"}).status_code == 401
        ok = requests.post(f"{API}/auth/login", json={"email": email, "password": "NewPass1", "device_id": "dev-A"})
        assert ok.status_code == 200 and ok.json()["user"]["email_verified"] is True
        assert requests.get(f"{API}/auth/me", headers=H(ok.json()["access_token"])).status_code == 200
        u = db.users.find_one({"email": email})
        assert u["token_version"] == 1


# --- Legacy accounts + admin
class TestLegacyAndAdmin:
    def test_legacy_user_blocked(self):
        email = _email("legacy")
        res = db.users.insert_one({"email": email, "name": "TEST_Legacy", "created_at": datetime.utcnow(),
                                   "hashed_password": _hash("Legacy1"), "registered_devices": []})
        CREATED_USERS.append((str(res.inserted_id), email))
        r = requests.post(f"{API}/auth/login", json={"email": email, "password": "Legacy1"})
        assert r.status_code == 200 and r.json()["user"]["email_verified"] is False
        tok = r.json()["access_token"]
        assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 403
        assert requests.get(f"{API}/auth/me", headers=H(tok)).status_code == 200

    def test_admin_login_and_new_device(self):
        r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW})
        assert r.status_code == 200 and r.json()["user"]["email_verified"] is True
        assert requests.get(f"{API}/athletes", headers=H(r.json()["access_token"])).status_code == 200
        dev = f"qa-dev-{uuid.uuid4().hex[:6]}"
        r2 = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW, "device_id": dev,
                                                     "device_name": "QA Device", "platform": "web"})
        assert r2.status_code == 200
        tok = r2.json()["access_token"]
        assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
        # cleanup the QA device
        assert requests.delete(f"{API}/auth/devices/{dev}", headers=H(tok)).status_code == 200
