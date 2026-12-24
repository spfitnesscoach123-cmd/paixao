"""RevenueCat webhook in the official event format.
Runs without a server or a real database:
    pip install mongomock-motor && cd backend && pytest tests/test_revenuecat_webhook_format.py
"""
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")

SECRET = "local-test-value"
for key, value in {"MONGO_URL": "mongodb://localhost:1", "DB_NAME": "webhook_test",
                   "JWT_SECRET_KEY": "local-test-value"}.items():
    os.environ[key] = value
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from dependencies import get_current_user  # noqa: E402
from routes.subscriptions import routes  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def ctx(monkeypatch):
    client = mongomock_motor.AsyncMongoMockClient()
    monkeypatch.setattr(routes, "db", client["webhook_test"])
    monkeypatch.setenv("REVENUECAT_WEBHOOK_SECRET", SECRET)
    uid = ObjectId()
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"_id": str(uid)}

    class Ctx:
        user = str(uid)
        http = TestClient(app)

        def run(self, coro_fn):
            import asyncio
            return asyncio.run(coro_fn(routes.db))

        def send(self, etype, auth=f"Bearer {SECRET}", eid=None, days=30, **fields):
            event = {"type": etype, "id": eid or uuid.uuid4().hex, "app_user_id": self.user,
                     "original_app_user_id": self.user, "aliases": [self.user], "product_id": "pro_mensal",
                     "period_type": "NORMAL", "environment": "SANDBOX", "store": "APP_STORE",
                     "entitlement_ids": ["pro"], "currency": "BRL", "price": 99.9,
                     "purchased_at_ms": int(NOW.timestamp() * 1000),
                     "expiration_at_ms": int((NOW + timedelta(days=days)).timestamp() * 1000),
                     "country_code": "BR", "subscriber_attributes": {}, **fields}
            headers = {"Authorization": auth} if auth else {}
            return self.http.post("/api/webhooks/revenuecat", json={"api_version": "1.0", "event": event}, headers=headers)

        def sub(self):
            return self.run(lambda db: db.subscriptions.find_one({"user_id": self.user}))

        def event(self, eid):
            return self.run(lambda db: db.webhook_events.find_one({"event_id": eid}))

        def current(self):
            return self.http.get("/api/subscription/current").json()

    c = Ctx()
    c.run(lambda db: db.users.insert_one({"_id": uid, "email": "coach@example.com"}))
    return c


def test_purchase(ctx):
    assert ctx.send("INITIAL_PURCHASE").json()["status"] == "success"
    assert ctx.sub()["status"] == "active" and ctx.sub()["plan"] == "pro"
    assert ctx.sub()["current_period_end"] == (NOW + timedelta(days=30)).replace(tzinfo=None)
    assert ctx.current()["status"] == "active"


def test_trial_then_paid(ctx):
    ctx.send("INITIAL_PURCHASE", period_type="TRIAL", price=0, days=7)
    assert ctx.sub()["status"] == "trial"
    assert ctx.current()["trial_end_date"] == (NOW + timedelta(days=7)).strftime("%Y-%m-%d")
    assert ctx.http.get(f"/api/subscription/revenuecat-status/{ctx.user}").json()["is_active"] is True
    ctx.send("RENEWAL", days=37)
    assert ctx.sub()["status"] == "active" and ctx.sub()["trial_end_date"] is None
    assert ctx.sub()["renewal_count"] == 1


def test_trial_last_day_still_active(ctx):
    ctx.send("INITIAL_PURCHASE", period_type="TRIAL", days=0.5)
    assert ctx.current()["status"] == "trial"


def test_cancellation_keeps_access_until_expiration(ctx):
    ctx.send("INITIAL_PURCHASE")
    ctx.send("CANCELLATION", cancel_reason="UNSUBSCRIBE")
    assert ctx.sub()["status"] == "active" and ctx.sub()["auto_renew"] is False
    ctx.send("UNCANCELLATION")
    assert ctx.sub()["auto_renew"] is True and ctx.sub()["cancelled_at"] is None
    ctx.send("EXPIRATION")
    assert ctx.sub()["status"] == "expired" and ctx.current()["status"] == "expired"


def test_late_expiration_does_not_end_newer_period(ctx):
    ctx.send("INITIAL_PURCHASE")
    ctx.send("RENEWAL", days=60)
    ctx.send("EXPIRATION", days=30)
    assert ctx.sub()["status"] == "active"
    ctx.send("INITIAL_PURCHASE", days=30)
    assert ctx.sub()["current_period_end"] == (NOW + timedelta(days=60)).replace(tzinfo=None)


def test_duplicate_is_ignored(ctx):
    ctx.send("INITIAL_PURCHASE")
    ctx.send("RENEWAL", eid="same", days=60)
    assert ctx.send("RENEWAL", eid="same", days=60).json()["status"] == "duplicate"
    assert ctx.sub()["renewal_count"] == 1


def test_failed_event_is_retried(ctx, monkeypatch):
    async def broken(user_id, event):
        raise RuntimeError("database offline")
    with monkeypatch.context() as m:
        m.setitem(routes.REVENUECAT_EVENT_HANDLERS, "INITIAL_PURCHASE", broken)
        assert ctx.send("INITIAL_PURCHASE", eid="retry").status_code == 500
    assert ctx.send("INITIAL_PURCHASE", eid="retry").json()["status"] == "success"
    assert ctx.event("retry")["processed"] is True and "error" not in ctx.event("retry")
    assert ctx.sub()["status"] == "active"


def test_anonymous_purchase_creates_no_subscription(ctx):
    anon = "$RCAnonymousID:abc"
    r = ctx.send("INITIAL_PURCHASE", eid="anon", app_user_id=anon, original_app_user_id=anon, aliases=[anon])
    assert r.status_code == 200 and r.json()["status"] == "unlinked"
    assert ctx.event("anon")["unlinked"] is True
    assert ctx.run(lambda db: db.subscriptions.count_documents({})) == 0


def test_account_found_in_aliases(ctx):
    anon = "$RCAnonymousID:abc"
    ctx.send("INITIAL_PURCHASE", app_user_id=anon, original_app_user_id=anon, aliases=[anon, ctx.user])
    assert ctx.sub()["status"] == "active"


def test_transfer_without_app_user_id(ctx):
    body = {"api_version": "1.0", "event": {"type": "TRANSFER", "id": "t1", "transferred_from": ["a"], "transferred_to": ["b"]}}
    r = ctx.http.post("/api/webhooks/revenuecat", json=body, headers={"Authorization": f"Bearer {SECRET}"})
    assert r.status_code == 200


def test_revenuecat_test_event(ctx):
    assert ctx.send("TEST", eid="ping").status_code == 200
    assert ctx.event("ping") is None and ctx.sub() is None


@pytest.mark.parametrize("auth", [None, "", "Bearer ", "Bearer wrong", f"Bearer {SECRET}x"])
def test_refused_without_the_right_secret(ctx, auth):
    assert ctx.send("INITIAL_PURCHASE", eid="no", auth=auth).status_code == 401
    r = ctx.http.post("/api/webhooks/revenuecat", content=b"not json", headers={"Authorization": auth or ""})
    assert r.status_code == 401
    assert ctx.event("no") is None and ctx.sub() is None


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"api_version": "1.0", "type": "RENEWAL", "id": "1", "event": {"app_user_id": "x"}}'])
def test_unknown_format_is_422(ctx, body):
    r = ctx.http.post("/api/webhooks/revenuecat", content=body, headers={"Authorization": f"Bearer {SECRET}"})
    assert r.status_code == 422
