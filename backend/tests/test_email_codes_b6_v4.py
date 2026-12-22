# Regression (iteration 46): B6 forgot-password must answer identically (status + body) for an existing vs
# unknown email on 1st, 2nd immediate and further repeats, with send working / failing / provider rate-limited.
# Run serially: pytest -n 0 this_file. Preview DB only. Cleans users/code docs it created by id/email.
import asyncio
import os
import sys
import time
import uuid
from datetime import datetime, timedelta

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

CREATED = []
CODE_EMAILS = []
LOOP = asyncio.new_event_loop()


def _fake(tag):
    return f"test_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _register(email):
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_B6"})
    assert r.status_code == 200, r.text
    CREATED.append(r.json()["user"]["id"])
    CODE_EMAILS.append(email)
    return r.json()


def _fp(email):
    r = requests.post(f"{API}/auth/forgot-password", json={"email": email})
    return r.status_code, r.json()


def _age(emails, secs=61):
    for e in emails:
        for d in db.email_codes.find({"email": e, "purpose": "reset"}):
            db.email_codes.update_one({"_id": d["_id"]}, {"$set": {"created_at": d["created_at"] - timedelta(seconds=secs)}})


def _sequence_http(email, other_emails_to_age):
    """1st, 2nd, 3rd immediate; then cooldown passes (docs aged) until hourly limit; then 1 more immediate."""
    out = [_fp(email)]
    time.sleep(3)  # let background send finish (success or failure)
    out += [_fp(email), _fp(email)]
    for _ in range(5):
        _age([email])
        out.append(_fp(email))
        time.sleep(1.5)
    out.append(_fp(email))
    return out


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for uid in CREATED:
        db.users.delete_one({"_id": ObjectId(uid)})
    for e in set(CODE_EMAILS):
        db.email_codes.delete_many({"email": e})


EXPECTED = ([(200, {"message": "IF_ACCOUNT_EXISTS_CODE_SENT"})]
            + [(429, {"detail": "CODE_RECENTLY_SENT"})] * 2
            + [(200, {"message": "IF_ACCOUNT_EXISTS_CODE_SENT"})] * 4
            + [(429, {"detail": "TOO_MANY_REQUESTS"})] * 2)


# B6(b) HTTP: existing account on undeliverable domain (provider rejects -> send_failed) vs unknown email
def test_B6_http_send_failing():
    ex, un = _fake("b6fx"), _fake("b6fu")
    CODE_EMAILS.append(un)
    _register(ex)
    a = _sequence_http(ex, [])
    b = _sequence_http(un, [])
    print("B6b existing:", a)
    print("B6b unknown :", b)
    docs = list(db.email_codes.find({"email": ex, "purpose": "reset"}))
    print("B6b existing docs send_failed:", [d.get("send_failed") for d in docs])
    assert a == b, (a, b)
    assert a == EXPECTED, a


# B6(a) HTTP: send really working (delivered+label@resend.dev) vs unknown resend.dev address; 1st + 2nd + 3rd
def test_B6_http_send_working():
    ex = f"delivered+lmpb6x{uuid.uuid4().hex[:6]}@resend.dev"
    un = f"delivered+lmpb6u{uuid.uuid4().hex[:6]}@resend.dev"
    CODE_EMAILS.append(un)
    _register(ex)
    a1, b1 = _fp(ex), _fp(un)
    time.sleep(4)
    a2, b2 = _fp(ex), _fp(un)
    a3, b3 = _fp(ex), _fp(un)
    doc = db.email_codes.find_one({"email": ex, "purpose": "reset"}, sort=[("created_at", -1)])
    print("B6a:", a1, b1, a2, b2, a3, b3, "existing send_failed:", doc.get("send_failed"), "used:", doc["used"])
    assert a1 == b1 == (200, {"message": "IF_ACCOUNT_EXISTS_CODE_SENT"})
    assert a2 == b2 == a3 == b3 == (429, {"detail": "CODE_RECENTLY_SENT"})
    if doc.get("send_failed"):
        pytest.skip("provider rejected/rate-limited delivered@resend.dev now (answers still identical)")
    assert doc["used"] is False


# B6(a,b,c) in-process: forgot_password route with send_email forced to succeed / 422 / 429 rate-limit / 503 / timeout
@pytest.mark.parametrize("mode", ["ok", "fail422", "rate429", "billing503", "timeout"])
def test_B6_inprocess_modes(mode):
    from fastapi import HTTPException
    from routes.auth import routes as R
    ex, un = _fake(f"b6i{mode[:3]}x"), _fake(f"b6i{mode[:3]}u")
    CODE_EMAILS.extend([ex, un])
    uid = db.users.insert_one({"email": ex, "name": "TEST_B6", "hashed_password": "x", "email_verified": True,
                               "created_at": datetime.utcnow(), "registered_devices": [], "token_version": 0}).inserted_id
    CREATED.append(str(uid))

    async def fake_send(**kw):
        await asyncio.sleep(0.05)
        if mode == "ok":
            return "fake-id"
        if mode == "fail422":
            raise HTTPException(422, "This email could not be sent")
        if mode == "rate429":
            raise HTTPException(429, "Too many emails, try again in a few minutes")
        if mode == "billing503":
            raise HTTPException(503, "Email is temporarily unavailable")
        raise TimeoutError("timeout")

    async def call(email):
        try:
            r = await R.forgot_password(R.ForgotPasswordRequest(email=email))
            res = (200, r)
        except HTTPException as e:
            res = (e.status_code, {"detail": e.detail})
        await asyncio.sleep(0.3)  # background task finishes
        return res

    async def seq(email):
        out = [await call(email), await call(email), await call(email)]
        for _ in range(5):
            _age([email])
            out.append(await call(email))
        out.append(await call(email))
        return out

    async def run():
        orig = R.send_email
        R.send_email = fake_send
        try:
            return await seq(ex), await seq(un)
        finally:
            R.send_email = orig

    a, b = LOOP.run_until_complete(run())
    print(f"B6 {mode} existing:", a)
    print(f"B6 {mode} unknown :", b)
    assert a == b, (a, b)
    assert a == EXPECTED, a
    da = list(db.email_codes.find({"email": ex, "purpose": "reset"}))
    db_ = list(db.email_codes.find({"email": un, "purpose": "reset"}))
    assert len(da) == len(db_) == 5
    if mode == "ok":
        assert not any(d.get("send_failed") for d in da)
    else:
        assert all(d.get("send_failed") is True and d["used"] is True for d in da), da
