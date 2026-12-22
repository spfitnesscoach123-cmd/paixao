# Regression (iteration 44): 6-digit email codes B1..B10 + new changes N1 (case-insensitive), N2 (generic register error),
# N3 (Resend path in emailer), B4 send_failed/cooldown, B9 admin excluded from new-device email
import asyncio
import os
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
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
sys.path.insert(0, '/app/backend')

ADMIN_EMAIL = "contato@loadmanagerpro.com.br"
ADMIN_PW = "#UAE2026"
KNOWN = "123456"
CREATED = []        # (user_id, email)
CODE_EMAILS = []    # emails whose code docs we created
LOG = "/var/log/supervisor/backend.err.log"
LOOP = asyncio.new_event_loop()  # one loop for in-process tests (motor client binds to the first loop)


def _email(tag):
    return f"test_{tag}_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"


def _hash(c):
    return bcrypt.hashpw(c.encode(), bcrypt.gensalt()).decode()


def H(t):
    return {"Authorization": f"Bearer {t}"}


def _register(tag, device="dev-A", email=None):
    email = email or _email(tag)
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_User",
                                                   "device_id": device, "device_name": "QA A", "platform": "web"})
    assert r.status_code == 200, r.text
    d = r.json()
    CREATED.append((d["user"]["id"], d["user"]["email"]))
    CODE_EMAILS.append(d["user"]["email"])
    return d["user"]["email"], d


def _known(email, purpose, **extra):
    """Insert a fresh 'really sent' code doc with code 123456 (provider rejects fake domains)."""
    now = datetime.utcnow()
    doc = {"email": email, "purpose": purpose, "code_hash": _hash(KNOWN), "attempts": 0, "used": False,
           "created_at": now, "expires_at": now + timedelta(minutes=15)}
    doc.update(extra)
    CODE_EMAILS.append(email)
    return db.email_codes.insert_one(doc).inserted_id


def _log_size():
    return os.path.getsize(LOG)


def _log_since(pos):
    with open(LOG, "rb") as f:
        f.seek(pos)
        return f.read().decode(errors="ignore")


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    for uid, email in CREATED:
        db.users.delete_one({"_id": ObjectId(uid)})
    for email in set(CODE_EMAILS):
        if not db.users.find_one({"email": email}):
            db.email_codes.delete_many({"email": email})


# B1 register -> unverified, blocked
def test_B1_register_unverified_blocked():
    email, d = _register("reg")
    assert d["access_token"] and d["user"]["email_verified"] is False
    r = requests.get(f"{API}/athletes", headers=H(d["access_token"]))
    assert r.status_code == 403 and r.json()["detail"] == "EMAIL_NOT_VERIFIED"
    me = requests.get(f"{API}/auth/me", headers=H(d["access_token"]))
    assert me.status_code == 200 and me.json()["email_verified"] is False
    doc = db.email_codes.find_one({"email": email, "purpose": "verify"})
    assert doc and doc["code_hash"].startswith("$2") and "code" not in doc
    # provider outcome decides: failed send -> send_failed+used; delivered -> usable
    assert (doc.get("send_failed") is True and doc["used"] is True) or (not doc.get("send_failed") and doc["used"] is False), doc


# B2 wrong code 400, right code verifies
def test_B2_confirm_wrong_then_right():
    email, d = _register("conf")
    tok = d["access_token"]
    _known(email, "verify")
    r = requests.post(f"{API}/auth/confirm-email", json={"code": "000000"}, headers=H(tok))
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE"
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert r.status_code == 200 and r.json()["email_verified"] is True
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200


# B3 reused / expired / 5 wrong attempts
def test_B3_reuse_expired_attempts():
    email, d = _register("reuse")
    tok = d["access_token"]
    _known(email, "verify")
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok)).status_code == 200
    db.users.update_one({"email": email}, {"$set": {"email_verified": False}})
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok))
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE", "reused"
    email2, d2 = _register("exp")
    _known(email2, "verify", expires_at=datetime.utcnow() - timedelta(minutes=1))
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN},
                         headers=H(d2["access_token"])).status_code == 400, "expired"
    email3, d3 = _register("att")
    oid = _known(email3, "verify")
    for _ in range(5):
        assert requests.post(f"{API}/auth/confirm-email", json={"code": "999999"},
                             headers=H(d3["access_token"])).status_code == 400
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN},
                         headers=H(d3["access_token"])).status_code == 400, "after 5 wrong"
    doc = db.email_codes.find_one({"_id": oid})
    assert doc["used"] is True and doc["attempts"] == 5


# B4a cooldown after a SUCCESSFUL send -> CODE_RECENTLY_SENT
def test_B4a_cooldown_after_successful_send():
    email, d = _register("cd")
    tok = d["access_token"]
    assert requests.post(f"{API}/auth/send-verification-code").status_code in (401, 403)
    _known(email, "verify")  # simulates a code really sent just now
    r = requests.post(f"{API}/auth/send-verification-code", headers=H(tok))
    assert r.status_code == 429 and r.json()["detail"] == "CODE_RECENTLY_SENT", r.text


# B4b real delivered@resend.dev flow: register sends, immediate resend -> CODE_RECENTLY_SENT
def test_B4b_real_delivered_resend_dev():
    email = f"delivered+lmpqa{uuid.uuid4().hex[:6]}@resend.dev"
    _, d = _register("deliv", email=email)
    doc = db.email_codes.find_one({"email": email, "purpose": "verify"}, sort=[("created_at", -1)])
    print("B4b doc send_failed:", doc.get("send_failed"), "used:", doc.get("used"))
    if doc.get("send_failed"):
        pytest.skip("provider rate-limited / rejected delivered@resend.dev right now")
    assert doc["used"] is False
    r = requests.post(f"{API}/auth/send-verification-code", headers=H(d["access_token"]))
    assert r.status_code == 429 and r.json()["detail"] == "CODE_RECENTLY_SENT", r.text


# B4c failed sends (provider forced to fail in-process): no cooldown, immediate resend allowed, count toward 5/hour
def test_B4c_failed_sends_no_cooldown_but_hourly_limit():
    from fastapi import HTTPException
    from routes.auth import routes as R
    email = _email("fail")
    CODE_EMAILS.append(email)

    async def failing_send(**kw):
        raise HTTPException(422, "This email could not be sent")

    async def run():
        orig = R.send_email
        R.send_email = failing_send
        out = []
        try:
            for _ in range(6):
                try:
                    await R._issue_code(email, "verify", "TEST")
                    out.append("ok")
                except HTTPException as e:
                    out.append(f"{e.status_code}:{e.detail}")
        finally:
            R.send_email = orig
        return out

    out = LOOP.run_until_complete(run())
    print("B4c in-process sends:", out)
    assert out[:5] == ["422:This email could not be sent"] * 5, out
    assert out[5] == "429:TOO_MANY_REQUESTS", out
    docs = list(db.email_codes.find({"email": email, "purpose": "verify"}))
    assert len(docs) == 5 and all(x.get("send_failed") is True and x["used"] is True for x in docs)


# B5 legacy endpoint removed
def test_B5_verify_email_removed():
    assert requests.post(f"{API}/auth/verify-email", json={"email": "x@lmp-qa-invalid.com"}).status_code == 404


# B6 forgot-password identical for existing vs unknown
def test_B6_forgot_identical():
    for i in range(3):
        existing, _ = _register(f"fp{i}")
        unknown = _email(f"nobody{i}")
        CODE_EMAILS.append(unknown)
        a = requests.post(f"{API}/auth/forgot-password", json={"email": existing, "to": "a@b.c", "html": "<i>"})
        b = requests.post(f"{API}/auth/forgot-password", json={"email": unknown})
        assert a.status_code == b.status_code == 200 and a.json() == b.json() == {"message": "IF_ACCOUNT_EXISTS_CODE_SENT"}
    a2 = requests.post(f"{API}/auth/forgot-password", json={"email": existing})
    b2 = requests.post(f"{API}/auth/forgot-password", json={"email": unknown})
    print("B6 2nd call:", a2.status_code, a2.text, b2.status_code, b2.text)
    assert a2.status_code == b2.status_code and a2.json() == b2.json()


# B7 reset-password flow + 2-device session invalidation
def test_B7_reset_flow():
    email, d = _register("rs", device="dev-A")
    tok_a = d["access_token"]
    l2 = requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1", "device_id": "dev-B"})
    assert l2.status_code == 200
    tok_b = l2.json()["access_token"]
    assert requests.post(f"{API}/auth/forgot-password", json={"email": email}).status_code == 200
    assert requests.post(f"{API}/auth/reset-password", json={"email": email, "new_password": "NewPass1"}).status_code == 422
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": "000000", "new_password": "NewPass1"})
    assert r.status_code == 400 and r.json()["detail"] == "INVALID_OR_EXPIRED_CODE"
    _known(email, "reset")
    r = requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN, "new_password": "NewPass1"})
    assert r.status_code == 200, r.text
    assert requests.get(f"{API}/auth/me", headers=H(tok_a)).status_code == 401
    assert requests.get(f"{API}/auth/me", headers=H(tok_b)).status_code == 401
    assert requests.post(f"{API}/auth/reset-password", json={"email": email, "code": KNOWN,
                                                            "new_password": "Other12"}).status_code == 400
    assert requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1"}).status_code == 401
    ok = requests.post(f"{API}/auth/login", json={"email": email, "password": "NewPass1", "device_id": "dev-A"})
    assert ok.status_code == 200 and requests.get(f"{API}/auth/me", headers=H(ok.json()["access_token"])).status_code == 200


# B8 legacy user without email_verified blocked until confirm
def test_B8_legacy_blocked():
    email = _email("legacy")
    res = db.users.insert_one({"email": email, "name": "TEST_Legacy", "created_at": datetime.utcnow(),
                               "hashed_password": _hash("Legacy1"), "registered_devices": []})
    CREATED.append((str(res.inserted_id), email))
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": "Legacy1"})
    assert r.status_code == 200 and r.json()["user"]["email_verified"] is False
    tok = r.json()["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 403
    _known(email, "verify")
    assert requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN}, headers=H(tok)).status_code == 200
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200


# B9a admin login + new device works (HTTP)
def test_B9a_admin_login_new_device():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW})
    assert r.status_code == 200 and r.json()["user"]["email_verified"] is True
    assert requests.get(f"{API}/athletes", headers=H(r.json()["access_token"])).status_code == 200
    dev = f"qa-dev-{uuid.uuid4().hex[:6]}"
    pos = _log_size()
    r2 = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PW, "device_id": dev,
                                                 "device_name": "QA Device", "platform": "web"})
    assert r2.status_code == 200
    tok = r2.json()["access_token"]
    assert requests.get(f"{API}/athletes", headers=H(tok)).status_code == 200
    time.sleep(3)
    print("B9a admin log delta:", repr(_log_since(pos)[-300:]))
    assert requests.delete(f"{API}/auth/devices/{dev}", headers=H(tok)).status_code == 200


# B9b normal user new device -> email attempt observable in backend log (fake domain rejected)
def test_B9b_normal_user_new_device_log():
    email, d = _register("nd", device="dev-A")
    time.sleep(2)
    pos = _log_size()
    r = requests.post(f"{API}/auth/login", json={"email": email, "password": "TestPass1", "device_id": "dev-NEW"})
    assert r.status_code == 200
    time.sleep(4)
    delta = _log_since(pos)
    print("B9b log delta:", repr(delta[-300:]))
    assert "Notification email not sent" in delta or "Email rejected" in delta


# B9c in-process: _notify_new_device called for normal user, NOT for admin
def test_B9c_inprocess_new_device_notify():
    from routes.auth import routes as R
    calls = []

    async def fake_notify(user, device):
        calls.append(user["email"])

    async def run():
        orig = R._notify_new_device
        R._notify_new_device = fake_notify
        try:
            dev = f"qa-ip-{uuid.uuid4().hex[:6]}"
            await R.login(R.UserLogin(email=ADMIN_EMAIL, password=ADMIN_PW, device_id=dev))
            await asyncio.sleep(0.2)
            admin_calls = list(calls)
            await R.db.users.update_one({"email": ADMIN_EMAIL}, {"$pull": {"registered_devices": {"device_id": dev}}})
            email, _ = _register("ip", device="dev-A")
            await R.login(R.UserLogin(email=email, password="TestPass1", device_id="dev-X"))
            await asyncio.sleep(0.2)
            return admin_calls, list(calls), email
        finally:
            R._notify_new_device = orig

    admin_calls, all_calls, email = LOOP.run_until_complete(run())
    assert ADMIN_EMAIL not in admin_calls, admin_calls
    assert all_calls == [email], all_calls


# B10 templates safe + extra fields ignored
def test_B10_templates_and_extra_fields():
    from emailer import code_email, password_changed_email, new_device_email
    for subj, html in [code_email("A", "123456", "verify"), code_email("A", "123456", "reset"),
                       password_changed_email("A"), new_device_email("A", "D", "web")]:
        low = html.lower()
        assert "href" not in low and "src=" not in low and "<form" not in low and "<input" not in low
        assert "LoadManager Pro" in html and "LoadManager Pro" in subj
    email, d = _register("x10")
    _known(email, "verify")
    r = requests.post(f"{API}/auth/confirm-email", json={"code": KNOWN, "to": "evil@x.com", "html": "<b>"},
                      headers=H(d["access_token"]))
    assert r.status_code == 200 and r.json()["email"] == email
    evil = f"evil_{uuid.uuid4().hex[:6]}@lmp-qa-invalid.com"
    time.sleep(1)
    requests.post(f"{API}/auth/forgot-password", json={"email": email, "to": [evil], "subject": "x"})
    assert db.email_codes.count_documents({"email": evil}) == 0


# N1+N2 case-insensitive email + generic register error
def test_N1_N2_case_insensitive_register_login():
    tag = uuid.uuid4().hex[:6]
    mixed = f"TEST_Ana.X{tag}@LMP-QA-Invalid.com"
    _, d = _register("n1", email=mixed)
    assert d["user"]["email"] == mixed.lower()
    assert db.users.find_one({"_id": ObjectId(d["user"]["id"])})["email"] == mixed.lower()
    for variant in (mixed.lower(), mixed, mixed.upper()):
        r = requests.post(f"{API}/auth/register", json={"email": variant, "password": "x123456", "name": "TEST_dup"})
        assert r.status_code == 400 and r.json()["detail"] == "REGISTRATION_FAILED", (variant, r.text)
        assert "already" not in r.text.lower()
        lg = requests.post(f"{API}/auth/login", json={"email": variant, "password": "TestPass1"})
        assert lg.status_code == 200, (variant, lg.text)
    assert db.users.count_documents({"email": {"$regex": f"^{mixed.lower().replace('.', '[.]')}$", "$options": "i"}}) == 1


# N1 legacy capitalised user: login any casing + forgot/reset with lowercase
def test_N1_legacy_capitalised_user():
    orig = f"Legacy.User{uuid.uuid4().hex[:6]}@Test-QA-Invalid.com"
    res = db.users.insert_one({"email": orig, "name": "TEST_LegacyCap", "created_at": datetime.utcnow(),
                               "hashed_password": _hash("Legacy1"), "registered_devices": [], "email_verified": True})
    CREATED.append((str(res.inserted_id), orig))
    CODE_EMAILS.append(orig.lower())
    for v in (orig, orig.lower()):
        assert requests.post(f"{API}/auth/login", json={"email": v, "password": "Legacy1"}).status_code == 200, v
    r = requests.post(f"{API}/auth/register", json={"email": orig.lower(), "password": "x123456", "name": "TEST_dup"})
    assert r.status_code == 400 and r.json()["detail"] == "REGISTRATION_FAILED"
    assert requests.post(f"{API}/auth/forgot-password", json={"email": orig.lower()}).status_code == 200
    doc = db.email_codes.find_one({"email": orig.lower(), "purpose": "reset"}, sort=[("created_at", -1)])
    assert doc and doc["code_hash"], "reset code doc for legacy capitalised user"
    _known(orig.lower(), "reset")
    r = requests.post(f"{API}/auth/reset-password", json={"email": orig.lower(), "code": KNOWN, "new_password": "NewLeg1"})
    assert r.status_code == 200, r.text
    assert requests.post(f"{API}/auth/login", json={"email": orig.lower(), "password": "NewLeg1"}).status_code == 200
    assert requests.post(f"{API}/auth/login", json={"email": orig, "password": "Legacy1"}).status_code == 401


# N3 emailer Resend path (monkeypatched httpx, env set only in this test process)
def test_N3_emailer_resend_and_emergent(monkeypatch):
    import emailer
    sent = []

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b, self.text = code, body, str(body)

        def json(self):
            return self._b

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            sent.append((url, headers, json))
            return Resp(200, {"id": "re_123"}) if "resend.com" in url else Resp(202, {"id": "em_1"})

    monkeypatch.setattr(emailer.httpx, "AsyncClient", FakeClient)
    subj, html = emailer.code_email("A", "123456", "verify")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.delenv("EMAIL_FROM", raising=False)
    assert asyncio.run(emailer.send_email(to=["a@b.com"], subject=subj, html=html)) == "re_123"
    url, h, p = sent[-1]
    assert url == "https://api.resend.com/emails" and h["Authorization"] == "Bearer re_test_key"
    assert p["from"] == "LoadManager Pro <nao-responda@loadmanagerpro.com.br>"
    assert p["reply_to"] == "contato@loadmanagerpro.com.br" and p["to"] == ["a@b.com"]
    monkeypatch.setenv("EMAIL_FROM", "Custom <x@loadmanagerpro.com.br>")
    asyncio.run(emailer.send_email(to=["a@b.com"], subject=subj, html=html))
    assert sent[-1][2]["from"] == "Custom <x@loadmanagerpro.com.br>"
    monkeypatch.delenv("RESEND_API_KEY")
    monkeypatch.setenv("EMERGENT_EMAIL_KEY", "dummy")
    assert asyncio.run(emailer.send_email(to=["a@b.com"], subject=subj, html=html)) == "em_1"
    assert sent[-1][0].endswith("/api/v1/email/send") and "resend.com" not in sent[-1][0]
    assert sent[-1][2]["contact_email"] == "contato@loadmanagerpro.com.br"
