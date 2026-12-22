# PROMPT 4: subscriptions only from a confirmed purchase (RevenueCat webhook). Removed /subscribe & /restore,
# /subscription/current never auto-creates a trial. Cleanup by exact ids. Never prints secrets.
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
LOCAL_8001 = "http://127.0.0.1:8001/api"
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]

ADMIN_EMAIL = "contato@loadmanagerpro.com.br"
ADMIN_PW = "#UAE2026"
KNOWN = "123456"

CREATED_USERS = []  # (user_id, email)
CREATED_SUB_IDS = []
EVENT_IDS = []
STATE = {}


def H(t):
    return {"Authorization": f"Bearer {t}"}


def _set_known_code(email, purpose="verify"):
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


def _register(tag):
    email = f"test_p4_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_P4",
                                                   "device_id": "p4-dev", "device_name": "QA P4", "platform": "web"},
                      timeout=30)
    assert r.status_code == 200, r.text
    d = r.json()
    CREATED_USERS.append((d["user"]["id"], d["user"]["email"]))
    return d["user"]["id"], d["user"]["email"], d["access_token"]


def _verified_user(tag):
    uid, email, tok = _register(tag)
    _set_known_code(email)
    c = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok), timeout=30)
    assert c.status_code == 200, c.text
    return uid, email, tok


def _subs(uid):
    return list(db.subscriptions.find({"user_id": uid}))


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for sid in CREATED_SUB_IDS:
        db.subscriptions.delete_one({"_id": sid})
    for uid, email in CREATED_USERS:
        db.subscriptions.delete_many({"user_id": uid})
        db.email_codes.delete_many({"email": email})
        db.users.delete_one({"_id": ObjectId(uid)})
    for eid in EVENT_IDS:
        db.webhook_events.delete_one({"event_id": eid})


@pytest.fixture(scope="module")
def user():
    uid, email, tok = _verified_user("u")
    return {"id": uid, "email": email, "token": tok}


# T1: removed routes /subscription/subscribe and /subscription/restore
class TestT1RemovedRoutes:
    def test_subscribe_removed_and_no_doc(self, user):
        before = _subs(user["id"])
        bodies = [{"plan": "pro"}, {"plan": "essencial"}, {"plan": "free_trial"}, {"plan": "enterprise"}, {}]
        for b in bodies:
            r = requests.post(f"{API}/subscription/subscribe", json=b, headers=H(user["token"]), timeout=20)
            assert r.status_code in (404, 405), (b, r.status_code, r.text[:200])
        r = requests.post(f"{API}/subscription/subscribe", json={"plan": "pro"}, timeout=20)
        assert r.status_code in (404, 405), r.status_code
        assert _subs(user["id"]) == before == []

    def test_restore_removed_and_no_doc(self, user):
        for b in [None, {}, {"plan": "pro"}]:
            r = requests.post(f"{API}/subscription/restore", json=b, headers=H(user["token"]), timeout=20)
            assert r.status_code in (404, 405), (b, r.status_code, r.text[:200])
        assert _subs(user["id"]) == []

    def test_restore_does_not_reactivate_cancelled(self, user):
        now = datetime.utcnow()
        sid = db.subscriptions.insert_one({
            "user_id": user["id"], "plan": "pro", "status": "cancelled", "source": "TEST_P4_seed",
            "start_date": now - timedelta(days=40), "cancelled_at": now - timedelta(days=5),
            "created_at": now - timedelta(days=40), "updated_at": now - timedelta(days=5)}).inserted_id
        CREATED_SUB_IDS.append(sid)
        snap = db.subscriptions.find_one({"_id": sid})
        for _ in range(2):
            r = requests.post(f"{API}/subscription/restore", json={}, headers=H(user["token"]), timeout=20)
            assert r.status_code in (404, 405), r.status_code
            r = requests.post(f"{API}/subscription/subscribe", json={"plan": "pro"}, headers=H(user["token"]),
                              timeout=20)
            assert r.status_code in (404, 405), r.status_code
        after = db.subscriptions.find_one({"_id": sid})
        assert after == snap
        assert len(_subs(user["id"])) == 1
        # /current must also not reactivate it
        c = requests.get(f"{API}/subscription/current", headers=H(user["token"]), timeout=20)
        assert c.status_code == 200
        assert c.json()["status"] == "expired" and c.json()["plan"] == "free_trial"
        assert db.subscriptions.find_one({"_id": sid}) == snap
        assert len(_subs(user["id"])) == 1

    def test_openapi_has_no_subscribe_restore(self):
        r = requests.get(f"{LOCAL_8001.rsplit('/api', 1)[0]}/openapi.json", timeout=20)
        if r.status_code != 200:
            pytest.skip("openapi not exposed")
        paths = r.json().get("paths", {})
        assert "/api/subscription/subscribe" not in paths
        assert "/api/subscription/restore" not in paths


# T2: GET /subscription/current with no subscription -> expired, nothing inserted
class TestT2CurrentNoAutoTrial:
    def test_current_expired_no_insert(self):
        uid, _, tok = _verified_user("c")
        total_before = db.subscriptions.count_documents({})
        assert db.subscriptions.count_documents({"user_id": uid}) == 0
        for _ in range(3):
            r = requests.get(f"{API}/subscription/current", headers=H(tok), timeout=20)
            assert r.status_code == 200, r.text
            d = r.json()
            assert d["plan"] == "free_trial"
            assert d["status"] == "expired"
            for k in ("plan_name", "price", "max_athletes", "current_athletes", "history_months", "features",
                      "limits_reached"):
                assert k in d
            assert d["days_remaining"] is None and d["trial_end_date"] is None
        assert db.subscriptions.count_documents({"user_id": uid}) == 0
        # global count: allow concurrent writes by others only if not for this user
        STATE["total_delta"] = db.subscriptions.count_documents({}) - total_before

    def test_check_feature_no_subscription(self, user):
        uid, _, tok = _verified_user("f")
        r = requests.get(f"{API}/subscription/check-feature/ai_insights", headers=H(tok), timeout=20)
        assert r.status_code == 200
        assert r.json() == {"has_access": False, "reason": "no_subscription"}
        assert db.subscriptions.count_documents({"user_id": uid}) == 0

    def test_current_unauthenticated(self):
        r = requests.get(f"{API}/subscription/current", timeout=20)
        assert r.status_code in (401, 403)


# T3: admin unaffected
class TestT3Admin:
    def test_admin_core_gets(self):
        devs_before = (db.users.find_one({"email": ADMIN_EMAIL}) or {}).get("registered_devices", [])
        subs_before = list(db.subscriptions.find({"user_id": str(db.users.find_one({"email": ADMIN_EMAIL})["_id"])}))
        r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW}, timeout=30)
        assert r.status_code == 200, r.text
        tok = r.json()["access_token"]
        for path in ["/auth/me", "/athletes", "/subscription/current", "/subscription/plans", "/auth/devices"]:
            g = requests.get(f"{API}{path}", headers=H(tok), timeout=30)
            assert g.status_code == 200, (path, g.status_code, g.text[:200])
        assert isinstance(requests.get(f"{API}/athletes", headers=H(tok), timeout=30).json(), list)
        me = requests.get(f"{API}/auth/me", headers=H(tok), timeout=30).json()
        assert me["email"] == ADMIN_EMAIL
        after = db.users.find_one({"email": ADMIN_EMAIL})
        assert after.get("registered_devices", []) == devs_before
        assert list(db.subscriptions.find({"user_id": str(after["_id"])})) == subs_before


# T4/T6: webhook still fail-closed on 8001 (no secret configured)
class TestT4Webhook:
    @pytest.mark.parametrize("base", [API, LOCAL_8001])
    def test_webhook_without_secret_401(self, user, base):
        eid = f"TEST_P4_{uuid.uuid4().hex}"
        EVENT_IDS.append(eid)
        now = int(time.time() * 1000)
        payload = {"api_version": "1.0", "type": "INITIAL_PURCHASE", "id": eid,
                   "event": {"app_user_id": user["id"], "product_id": "TEST_p4", "store": "APP_STORE",
                             "purchased_at_ms": now, "expiration_at_ms": now + 86400000}}
        before = len(_subs(user["id"]))
        for auth in [None, "", "Bearer ", "Bearer x", "random"]:
            h = {"Content-Type": "application/json"}
            if auth is not None:
                h["Authorization"] = auth
            r = requests.post(f"{base}/webhooks/revenuecat", json=payload, headers=h, timeout=20)
            assert r.status_code == 401, (auth, r.status_code)
        assert db.webhook_events.count_documents({"event_id": eid}) == 0
        assert len(_subs(user["id"])) == before


# T6: Prompt 1 regression: register -> 403 -> code -> confirm -> 200
class TestT6Prompt1:
    def test_register_code_confirm(self):
        uid, email, tok = _register("r")
        r = requests.get(f"{API}/athletes", headers=H(tok), timeout=20)
        assert r.status_code == 403, r.status_code
        _set_known_code(email)
        c = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok), timeout=20)
        assert c.status_code == 200, c.text
        assert c.json().get("email_verified") is True
        r = requests.get(f"{API}/athletes", headers=H(tok), timeout=20)
        assert r.status_code == 200
        assert db.subscriptions.count_documents({"user_id": uid}) == 0
