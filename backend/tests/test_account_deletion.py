"""Account deletion removes all data of the account, and only of that account.
Runs without a server or a real database:
    pip install mongomock-motor && cd backend && pytest tests/test_account_deletion.py
"""
import asyncio
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")

BACKEND = Path(__file__).resolve().parents[1]
for key, value in {"MONGO_URL": "mongodb://localhost:1", "DB_NAME": "deletion_test",
                   "JWT_SECRET_KEY": "local-test-value"}.items():
    os.environ[key] = value
sys.path.insert(0, str(BACKEND))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import dependencies  # noqa: E402
from routes.account import routes as account  # noqa: E402
from routes.auth import routes as auth  # noqa: E402

PASSWORD = "Local-Test-1234"
OTHER = {"athletes", "token_usage", "subscriptions", "webhook_events", "email_codes", "users"}


async def _seed(db, email, as_object_id=False):
    uid = (await db.users.insert_one({
        "email": email, "name": "Coach", "hashed_password": dependencies.hash_password(PASSWORD),
        "created_at": datetime.utcnow(), "email_verified": True, "token_version": 0,
        "registered_devices": [{"device_id": "d1", "device_name": "iPhone"}], "phone": "123",
    })).inserted_id
    owner = uid if as_object_id else str(uid)
    athlete = (await db.athletes.insert_one({"coach_id": owner, "name": "Atleta"})).inserted_id
    for name in account.COACH_DATA_COLLECTIONS:
        await db[name].insert_one({"coach_id": owner, "athlete_id": str(athlete), "token_id": f"T-{uid}"})
    await db.token_usage.insert_one({"token_id": f"T-{uid}", "athlete_id": str(athlete)})
    await db.subscriptions.insert_one({"user_id": str(uid)})
    await db.webhook_events.insert_one({"user_id": str(uid), "app_user_id": str(uid)})
    await db.email_codes.insert_one({"email": email, "purpose": "verify"})
    return str(uid)


@pytest.fixture
def ctx(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["deletion_test"]
    for module in (account, auth, dependencies):
        monkeypatch.setattr(module, "db", db)

    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr(account, "delete_revenuecat_subscriber", nothing)
    monkeypatch.setattr(auth, "_issue_code", nothing)
    app = FastAPI()
    app.include_router(account.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")

    class Ctx:
        http = TestClient(app, raise_server_exceptions=False)
        a = asyncio.run(_seed(db, "a@example.com"))
        b = asyncio.run(_seed(db, "b@example.com"))

        def headers(self, uid):
            return {"Authorization": f"Bearer {dependencies.create_access_token({'sub': uid, 'tv': 0})}"}

        def delete(self, uid, **body):
            return self.http.post("/api/account/request-deletion", json=body, headers=self.headers(uid))

        def counts(self):
            async def go():
                return {n: await db[n].count_documents({})
                        for n in [*account.COACH_DATA_COLLECTIONS, *OTHER]}
            return asyncio.run(go())

        def user(self, uid):
            return asyncio.run(db.users.find_one({"_id": ObjectId(uid)}))
    Ctx.db = db
    return Ctx()


def test_everything_of_the_account_is_removed_and_the_other_account_is_kept(ctx):
    assert ctx.delete(ctx.a).json()["status"] == "DELETED"
    counts = ctx.counts()
    assert counts.pop("users") == 2
    assert set(counts.values()) == {1}, counts

    async def left():
        found = []
        for name in counts:
            async for doc in ctx.db[name].find({}):
                if ctx.a in str(doc) or "a@example.com" in str(doc):
                    found.append(name)
        return found
    assert asyncio.run(left()) == []
    assert ctx.user(ctx.b)["email"] == "b@example.com"
    assert ctx.http.get("/api/auth/me", headers=ctx.headers(ctx.b)).status_code == 200


def test_owner_saved_as_object_id_is_also_removed(ctx):
    c = asyncio.run(_seed(ctx.db, "c@example.com", as_object_id=True))
    ctx.delete(c)
    counts = ctx.counts()
    counts.pop("users")
    assert set(counts.values()) == {2}, counts


def test_user_record_keeps_no_personal_data(ctx):
    ctx.delete(ctx.a)
    user = ctx.user(ctx.a)
    assert "a@example.com" not in str(user) and "iPhone" not in str(user) and "phone" not in user
    assert user["account_deletion_status"] == "DELETED" and user["deleted_at"]


def test_old_session_and_old_login_stop_working(ctx):
    ctx.delete(ctx.a)
    assert ctx.http.get("/api/auth/me", headers=ctx.headers(ctx.a)).status_code == 401
    login = ctx.http.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})
    assert login.status_code == 401


def test_same_email_can_sign_up_again_with_an_empty_account(ctx):
    ctx.delete(ctx.a)
    new = ctx.http.post("/api/auth/register",
                        json={"email": "a@example.com", "name": "Novo", "password": PASSWORD})
    assert new.status_code == 200, new.text
    assert new.json()["user"]["id"] != ctx.a


def test_active_subscription_keeps_everything_until_the_date(ctx):
    before = ctx.counts()
    when = (datetime.utcnow() + timedelta(days=5)).isoformat() + "Z"
    response = ctx.delete(ctx.a, has_active_subscription=True, expiration_date=when)
    assert response.json()["status"] == "PENDING"
    assert ctx.counts() == before
    assert ctx.user(ctx.a)["email"] == "a@example.com"


def test_scheduled_deletion_runs_after_the_date(ctx):
    asyncio.run(ctx.db.users.update_one({"_id": ObjectId(ctx.a)}, {"$set": {
        "account_deletion_status": "PENDING",
        "deletion_scheduled_for": datetime.utcnow() - timedelta(minutes=1)}}))
    assert ctx.http.post("/api/account/process-pending-deletions").json() == {"processed": 1, "deleted": 1}
    assert ctx.user(ctx.a)["account_deletion_status"] == "DELETED"
    assert ctx.counts()["gps_data"] == 1


def test_no_collection_of_the_code_is_forgotten():
    used = {"athlete_load_metrics"}
    for path in BACKEND.rglob("*.py"):
        if "tests" in path.parts or path.name == "server_original_backup.py":
            continue
        used |= set(re.findall(r"\bdb\.([a-z_]+)\.(?:insert|update|replace|find|bulk|delete|count|aggregate)",
                               path.read_text(encoding="utf-8")))
    assert used - set(account.COACH_DATA_COLLECTIONS) - OTHER == set()
