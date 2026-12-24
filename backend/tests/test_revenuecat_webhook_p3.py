# PROMPT 3: RevenueCat webhook fail-closed auth (POST /api/webhooks/revenuecat). Never prints the webhook secret.
import os
import secrets
import subprocess
import sys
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
PORT = 8056
LOCAL = f"http://127.0.0.1:{PORT}/api"
WEBHOOK = "/webhooks/revenuecat"
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]

ADMIN_EMAIL = "contato@loadmanagerpro.com.br"
ADMIN_PW = "#UAE2026"
KNOWN = "123456"
SECRET = secrets.token_urlsafe(48)  # generated in-process, passed only via subprocess env, never printed
LOG_PATH = "/tmp/rc_p3_8056.log"

CREATED_USERS = []  # (user_id, email)
EVENT_IDS = []
STATE = {}


def H(t):
    return {"Authorization": f"Bearer {t}"}


def _email(tag):
    return f"test_p3_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _set_known_code(email, purpose):
    h = bcrypt.hashpw(KNOWN.encode(), bcrypt.gensalt()).decode()
    for _ in range(10):
        d = db.email_codes.find_one({"email": email, "purpose": purpose, "used": False, "code_hash": {"$ne": None}},
                                    sort=[("created_at", -1)])
        if d:
            db.email_codes.update_one({"_id": d["_id"]}, {"$set": {"code_hash": h}})
            return
        time.sleep(0.5)
    now = datetime.utcnow()
    db.email_codes.insert_one({"email": email, "purpose": purpose, "code_hash": h, "attempts": 0, "used": False,
                               "created_at": now, "expires_at": now + timedelta(minutes=15)})


def _verified_user(tag):
    email = _email(tag)
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_P3",
                                                   "device_id": "p3-dev", "device_name": "QA P3", "platform": "web"})
    assert r.status_code == 200, r.text
    d = r.json()
    uid = d["user"]["id"]
    CREATED_USERS.append((uid, d["user"]["email"]))
    _set_known_code(d["user"]["email"], "verify")
    c = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(d["access_token"]))
    assert c.status_code == 200, c.text
    return uid, d["access_token"]


def _event(uid, etype="INITIAL_PURCHASE", eid=None):
    eid = eid or f"TEST_P3_{uuid.uuid4().hex}"
    EVENT_IDS.append(eid)
    now = int(time.time() * 1000)
    # Official format: "type" and "id" go inside "event"
    return {"api_version": "1.0",
            "event": {"type": etype, "id": eid, "app_user_id": uid, "original_app_user_id": uid, "product_id": "TEST_p3_pro_monthly",
                      "environment": "SANDBOX", "store": "APP_STORE", "entitlement_ids": ["pro"],
                      "currency": "BRL", "price": 1.0, "event_timestamp_ms": now, "purchased_at_ms": now,
                      "expiration_at_ms": now + 30 * 24 * 3600 * 1000}}


def _post(base, payload, auth=None):
    headers = {"Content-Type": "application/json"}
    if auth is not None:
        headers["Authorization"] = auth
    return requests.post(f"{base}{WEBHOOK}", json=payload, headers=headers, timeout=20)


def _rc_subs(uid):
    return list(db.subscriptions.find({"user_id": uid, "source": "revenuecat"}))


def _wrong_same_len():
    w = secrets.token_urlsafe(48)
    while w == SECRET:
        w = secrets.token_urlsafe(48)
    assert len(w) == len(SECRET)
    return w


@pytest.fixture(scope="module", autouse=True)
def server_8056():
    env = {**os.environ, "REVENUECAT_WEBHOOK_SECRET": SECRET}
    log = open(LOG_PATH, "w")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--port", str(PORT)], cwd="/app/backend",
                         env=env, stdout=log, stderr=subprocess.STDOUT)
    ok = False
    for _ in range(60):
        try:
            if requests.get(f"{LOCAL}/subscription/plans", timeout=2).status_code == 200:
                ok = True
                break
        except requests.exceptions.RequestException:
            pass
        time.sleep(1)
    if not ok:
        p.kill()
        pytest.fail("second server on port 8056 did not start")
    yield p
    p.terminate()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    log.close()
    # cleanup only by exact ids created here
    for uid, email in CREATED_USERS:
        db.subscriptions.delete_many({"user_id": uid})
        db.users.delete_one({"_id": ObjectId(uid)})
        db.email_codes.delete_many({"email": email})
    for eid in EVENT_IDS:
        db.webhook_events.delete_many({"event_id": eid})


# T1a correct secret with "Bearer " prefix -> 200 and active pro subscription
def test_T1a_bearer_secret_accepted():
    uid, tok = _verified_user("t1a")
    ev = _event(uid)
    r = _post(LOCAL, ev, f"Bearer {SECRET}")
    assert r.status_code == 200, r.text
    assert r.json().get("status") == "success"
    subs = _rc_subs(uid)
    assert len(subs) == 1 and subs[0]["status"] == "active" and subs[0]["plan"] == "pro"
    evs = list(db.webhook_events.find({"event_id": ev["event"]["id"]}))
    assert len(evs) == 1 and evs[0]["processed"] is True
    cur = requests.get(f"{API}/subscription/current", headers=H(tok))
    assert cur.status_code == 200, cur.text
    assert cur.json()["plan"] == "pro" and cur.json()["status"] == "active", cur.json()
    st = requests.get(f"{API}/subscription/revenuecat-status/{uid}", headers=H(tok))
    assert st.status_code == 200 and st.json()["is_active"] is True, st.text
    STATE["t1a"] = {"uid": uid, "event": ev, "updated_at": subs[0]["updated_at"]}


# T1b correct secret without "Bearer " prefix -> 200
def test_T1b_raw_secret_accepted():
    uid, tok = _verified_user("t1b")
    ev = _event(uid)
    r = _post(LOCAL, ev, SECRET)
    assert r.status_code == 200, r.text
    assert r.json().get("status") == "success"
    subs = _rc_subs(uid)
    assert len(subs) == 1 and subs[0]["status"] == "active"


# T2 refused auth variants on 8056 -> 401, nothing stored, no subscription change
def test_T2_refused_on_8056():
    uid, tok = _verified_user("t2")
    variants = [None, "", "Bearer ", f"Bearer {_wrong_same_len()}", _wrong_same_len(),
                f"Bearer {SECRET[:-1]}", f"Bearer {SECRET}x", f"Bearer {secrets.token_hex(8)}",
                f"Basic {SECRET}"]
    eid = f"TEST_P3_{uuid.uuid4().hex}"
    for v in variants:
        r = _post(LOCAL, _event(uid, eid=eid), v)
        assert r.status_code == 401, (r.status_code, r.text[:200])
        assert r.json().get("detail") == "Unauthorized"
        assert SECRET not in r.text
    assert _rc_subs(uid) == []
    assert db.subscriptions.count_documents({"user_id": uid}) == 0
    assert db.webhook_events.count_documents({"event_id": eid}) == 0
    # the same (previously refused) event id is processed normally once auth is correct -> proves not stored
    r = _post(LOCAL, _event(uid, eid=eid), f"Bearer {SECRET}")
    assert r.status_code == 200 and r.json().get("status") == "success", r.text


# T2b refused CANCELLATION with wrong secret does not change an existing active subscription
def test_T2b_refused_does_not_change_existing():
    st = STATE.get("t1a")
    if not st:
        pytest.skip("T1a did not run")
    r = _post(LOCAL, _event(st["uid"], etype="CANCELLATION"), f"Bearer {_wrong_same_len()}")
    assert r.status_code == 401
    subs = _rc_subs(st["uid"])
    assert len(subs) == 1 and subs[0]["status"] == "active"


# T3 main preview server (no secret configured) refuses everything, including the 8056 secret
def test_T3_main_server_refuses_all():
    uid, tok = _verified_user("t3")
    eid = f"TEST_P3_{uuid.uuid4().hex}"
    variants = [None, "", "Bearer ", "Bearer", "bearer  ", f"Bearer {secrets.token_urlsafe(48)}",
                secrets.token_urlsafe(48), "Bearer null", "Bearer undefined", f"Bearer {SECRET}", SECRET]
    for etype in ["INITIAL_PURCHASE", "RENEWAL", "UNCANCELLATION"]:
        for v in variants:
            r = _post(API, _event(uid, etype=etype, eid=eid), v)
            assert r.status_code == 401, (etype, r.status_code, r.text[:200])
            assert r.json().get("detail") == "Unauthorized"
    assert db.subscriptions.count_documents({"user_id": uid}) == 0
    assert db.webhook_events.count_documents({"event_id": eid}) == 0


# T4 same accepted event id twice -> duplicate response, single record, no double processing
def test_T4_duplicate_event_idempotent():
    st = STATE.get("t1a")
    if not st:
        pytest.skip("T1a did not run")
    r = _post(LOCAL, st["event"], f"Bearer {SECRET}")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "duplicate", "message": "Event already processed"}
    assert db.webhook_events.count_documents({"event_id": st["event"]["event"]["id"]}) == 1
    subs = _rc_subs(st["uid"])
    assert len(subs) == 1 and subs[0]["updated_at"] == st["updated_at"]
    # same id again without "Bearer " prefix -> also duplicate
    r2 = _post(LOCAL, st["event"], SECRET)
    assert r2.status_code == 200 and r2.json().get("status") == "duplicate"


# OBS existing-logic check: user already has the default trial before buying -> what /subscription/current shows
def test_OBS_purchase_after_trial_current_plan():
    uid, tok = _verified_user("obs")
    pre = requests.get(f"{API}/subscription/current", headers=H(tok))
    assert pre.status_code == 200 and pre.json()["plan"] == "free_trial"
    r = _post(LOCAL, _event(uid), f"Bearer {SECRET}")
    assert r.status_code == 200, r.text
    cur = requests.get(f"{API}/subscription/current", headers=H(tok)).json()
    STATE["obs"] = cur["plan"]
    print(f"OBS /subscription/current after purchase (user had trial): plan={cur['plan']} status={cur['status']}")
    assert cur["plan"] == "pro", f"current shows {cur['plan']}/{cur['status']} although revenuecat sub is active"


# T5 regression: admin login + athletes on public URL
def test_T5a_admin_login_athletes():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW})
    assert r.status_code == 200, r.text
    a = requests.get(f"{API}/athletes", headers=H(r.json()["access_token"]))
    assert a.status_code == 200 and isinstance(a.json(), list)


# T5b regression Prompt 1: register -> 403 before verify -> code -> confirm -> 200
def test_T5b_register_confirm():
    email = _email("reg")
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_P3",
                                                   "device_id": "p3-dev", "device_name": "QA P3", "platform": "web"})
    assert r.status_code == 200, r.text
    d = r.json()
    CREATED_USERS.append((d["user"]["id"], d["user"]["email"]))
    tok = d["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 403
    _set_known_code(d["user"]["email"], "verify")
    c = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert c.status_code == 200 and c.json().get("email_verified") is True, c.text
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200


# T5c regression Prompt 2: server refuses to start without JWT_SECRET_KEY
def test_T5c_no_jwt_key_refuses_start():
    env = {**os.environ, "JWT_SECRET_KEY": ""}
    env.pop("REVENUECAT_WEBHOOK_SECRET", None)
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--port", "8057"], cwd="/app/backend",
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        out, _ = p.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        pytest.fail("server kept running without JWT_SECRET_KEY")
    assert p.returncode != 0 and "JWT_SECRET_KEY is not set" in out
    assert "Application startup complete" not in out


# Secret never leaked in the 8056 server log
def test_Z_secret_not_in_logs():
    with open(LOG_PATH) as f:
        assert SECRET not in f.read()
