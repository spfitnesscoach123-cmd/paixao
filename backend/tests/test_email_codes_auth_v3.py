# Regression (iteration 45): N4 failed resend keeps inbox code valid, N5 password rule (register + reset),
# N6 atomic attempt reservation under parallel wrong-code requests. Run serially: pytest -n 0 this_file
import asyncio
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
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
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
sys.path.insert(0, '/app/backend')

KNOWN = "123456"
CREATED = []      # user ids
CODE_EMAILS = []  # emails whose code docs we created
LOOP = asyncio.new_event_loop()


def _email(tag):
    return f"test_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _hash(c):
    return bcrypt.hashpw(c.encode(), bcrypt.gensalt()).decode()


def H(t):
    return {"Authorization": f"Bearer {t}"}


def _reg(tag, pw="TestPass1"):
    email = _email(tag)
    CODE_EMAILS.append(email)
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": pw, "name": "TEST_User"})
    if r.status_code == 200:
        CREATED.append(r.json()["user"]["id"])
    return email, r


def _known(email, purpose, age_s=0, **extra):
    now = datetime.utcnow() - timedelta(seconds=age_s)
    doc = {"email": email, "purpose": purpose, "code_hash": _hash(KNOWN), "attempts": 0, "used": False,
           "created_at": now, "expires_at": now + timedelta(minutes=15)}
    doc.update(extra)
    CODE_EMAILS.append(email)
    return db.email_codes.insert_one(doc).inserted_id


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for uid in CREATED:
        db.users.delete_one({"_id": ObjectId(uid)})
    for email in set(CODE_EMAILS):
        db.email_codes.delete_many({"email": email})


# N5 password rule on register
@pytest.mark.parametrize("pw,ok", [("abcdef", False), ("123456", False), ("abc12", False),
                                   ("abc123", True), ("Abc12!", True)])
def test_N5_register_password_rule(pw, ok):
    _, r = _reg("pw", pw)
    if ok:
        assert r.status_code == 200, r.text
        assert r.json()["user"]["email_verified"] is False
    else:
        assert r.status_code == 400 and r.json()["detail"] == "WEAK_PASSWORD", r.text


# N5 reset with weak password -> 400 WEAK_PASSWORD, code NOT consumed; same code works with valid pw
def test_N5_reset_weak_does_not_consume_code():
    email, r = _reg("rw")
    assert r.status_code == 200
    db.email_codes.delete_many({"email": email, "purpose": "reset"})
    cid = _known(email, "reset")
    for weak in ("abcdef", "123456", "abc12"):
        w = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": weak})
        assert w.status_code == 400 and w.json()["detail"] == "WEAK_PASSWORD", w.text
    doc = db.email_codes.find_one({"_id": cid})
    assert doc["used"] is False and doc["attempts"] == 0, doc
    ok = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "abc123"})
    assert ok.status_code == 200, ok.text
    assert requests.post(f"{API}/auth/login", json={"email": email, "password": "abc123"}).status_code == 200


# N5 existing account with an old weak password can still log in
def test_N5_legacy_weak_password_login():
    email = _email("weakold")
    uid = db.users.insert_one({"email": email, "name": "TEST_Weak", "hashed_password": _hash("abcdef"),
                               "created_at": datetime.utcnow(), "registered_devices": [],
                               "email_verified": True, "token_version": 0}).inserted_id
    CREATED.append(str(uid))
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": "abcdef"})
    assert r.status_code == 200, r.text
    assert requests.get(f"{API}/athletes", headers=H(r.json()["access_token"])).status_code == 200


# N4 failing resend keeps the code already in the inbox valid
def test_N4_failed_resend_keeps_inbox_code():
    from fastapi import HTTPException
    from routes.auth import routes as R
    email, r = _reg("n4")
    assert r.status_code == 200
    tok = r.json()["access_token"]
    db.email_codes.delete_many({"email": email, "purpose": "verify"})
    inbox = _known(email, "verify", age_s=120)  # delivered 2 min ago -> cooldown passed

    async def failing_send(**kw):
        raise HTTPException(422, "This email could not be sent")

    async def run():
        orig = R.send_email
        R.send_email = failing_send
        try:
            await R._issue_code(email, "verify", "TEST")
            return "ok"
        except HTTPException as e:
            return f"{e.status_code}:{e.detail}"
        finally:
            R.send_email = orig

    out = LOOP.run_until_complete(run())
    assert out == "422:This email could not be sent", out
    assert db.email_codes.find_one({"_id": inbox})["used"] is False
    failed = db.email_codes.find_one({"email": email, "purpose": "verify", "send_failed": True})
    assert failed and failed["used"] is True
    c = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert c.status_code == 200 and c.json()["email_verified"] is True, c.text


def _parallel(fn, n=20):
    with ThreadPoolExecutor(max_workers=n) as ex:
        return list(ex.map(lambda _: fn(), range(n)))


# N6 parallel wrong codes on reset-password: attempts <=5, code burned, correct code then fails
def test_N6_parallel_wrong_reset():
    email, r = _reg("n6r")
    assert r.status_code == 200
    db.email_codes.delete_many({"email": email, "purpose": "reset"})
    cid = _known(email, "reset")
    res = _parallel(lambda: requests.post(f"{API}/auth/reset-password",
                                          json={"email": email, "code": "000000", "new_password": "abc123"}).status_code)
    assert all(s == 400 for s in res), res
    doc = db.email_codes.find_one({"_id": cid})
    print("N6 reset attempts:", doc["attempts"], "used:", doc["used"])
    assert doc["attempts"] <= 5 and doc["used"] is True, doc
    ok = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "abc123"})
    assert ok.status_code == 400 and ok.json()["detail"] == "INVALID_OR_EXPIRED_CODE"


# N6 parallel wrong codes on confirm-email
def test_N6_parallel_wrong_confirm():
    email, r = _reg("n6c")
    assert r.status_code == 200
    tok = r.json()["access_token"]
    db.email_codes.delete_many({"email": email, "purpose": "verify"})
    cid = _known(email, "verify")
    res = _parallel(lambda: requests.post(f"{API}/auth/confirm-email", json={"code": "111111"},
                                          headers=H(tok)).status_code)
    assert all(s == 400 for s in res), res
    doc = db.email_codes.find_one({"_id": cid})
    print("N6 confirm attempts:", doc["attempts"], "used:", doc["used"])
    assert doc["attempts"] <= 5 and doc["used"] is True, doc
    ok = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert ok.status_code == 400
    assert requests.get(f"{API}/auth/me", headers=H(tok)).json()["email_verified"] is False
