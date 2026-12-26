"""CSV import and dashboard reads must not go back to one database trip per row.

Uses a simulated database only: safe to run anywhere.
"""
import asyncio
import io
import json
import os
import random
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["MONGO_URL"] = "mongodb://127.0.0.1:1/teste"
os.environ["DB_NAME"] = "teste"
os.environ.setdefault("JWT_SECRET_KEY", "only-for-local-tests-0123456789abcdef")

mongomock_motor = pytest.importorskip("mongomock_motor")
mongomock = pytest.importorskip("mongomock")

from bson import ObjectId  # noqa: E402
from fastapi import UploadFile  # noqa: E402
from pymongo.errors import BulkWriteError  # noqa: E402

from load_engine.rolling_load_engine import RollingLoadEngine  # noqa: E402
from routes.csv_import import routes as csv_routes  # noqa: E402

COACH = "coach-1"
IGNORED = {"_id", "created_at", "updated_at"}


def day(ago):
    return str(date.today() - timedelta(days=ago))


@pytest.fixture
def database(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["teste"]
    monkeypatch.setattr(csv_routes, "db", db)
    monkeypatch.setattr(csv_routes, "load_engine", RollingLoadEngine(db))
    return db


@pytest.fixture
def trips(monkeypatch):
    count = {"total": 0, "depth": 0}
    for name in ("find", "find_one", "insert_one", "insert_many", "update_one",
                 "distinct", "aggregate", "bulk_write"):
        original = getattr(mongomock.Collection, name)

        def counted(self, *args, _original=original, **kwargs):
            if count["depth"] == 0:
                count["total"] += 1
            count["depth"] += 1
            try:
                return _original(self, *args, **kwargs)
            finally:
                count["depth"] -= 1

        monkeypatch.setattr(mongomock.Collection, name, counted)
    return count


def csv_file(athletes=24, session_date=None):
    lines = ["Player Name,Period Name,Date,Total Distance"]
    for i in range(athletes):
        for period in ("Session", "1st Half", "2nd Half"):
            lines.append(f"Atleta {i:02d},{period},{session_date or day(0)},{5000 + i}")
    return UploadFile(io.BytesIO("\n".join(lines).encode()), filename="teste.csv")


MAPPING = json.dumps({
    "athlete_name": "Player Name", "period_name": "Period Name",
    "session_date": "Date", "total_distance": "Total Distance",
})


def run_import(file):
    return csv_routes.csv_import_mapped(
        file=file, mapping_json=MAPPING, create_missing=True, activity_name=None,
        session_total_period="Session", current_user={"_id": COACH},
    )


@pytest.mark.parametrize("ago", [0, 60])
def test_import_uses_few_trips_even_for_old_sessions(database, trips, ago):
    async def scenario():
        await run_import(csv_file())
        trips["total"] = 0
        return await run_import(csv_file(session_date=day(ago)))

    result = asyncio.run(scenario())
    assert result["records_imported"] == 72
    assert result["errors"] == []
    assert trips["total"] <= 8


def test_rejected_row_is_reported_and_the_others_are_kept(database, monkeypatch):
    collection = type(database.gps_data)
    original = collection.insert_many

    async def one_rejected(self, docs, **kwargs):
        if self.name != "gps_data":
            return await original(self, docs, **kwargs)
        await original(self, docs[:2] + docs[3:], **kwargs)
        raise BulkWriteError({"writeErrors": [{"index": 2, "errmsg": "rejected"}]})

    monkeypatch.setattr(collection, "insert_many", one_rejected, raising=False)
    result = asyncio.run(run_import(csv_file(athletes=2)))
    assert result["records_imported"] == 5
    assert result["imported_by_athlete"] == {"Atleta 00": 2, "Atleta 01": 3}
    assert result["errors"] == ["Error importing Atleta 00: rejected"]


@pytest.mark.parametrize("seed", range(5))
def test_batch_matches_day_by_day_calculation(seed):
    rnd = random.Random(seed)
    athletes = [str(ObjectId()) for _ in range(6)]
    rows = [
        {
            "athlete_id": aid, "coach_id": COACH, "date": day(ago),
            "session_name": f"S{ago}", "period_name": period,
            "total_distance": rnd.uniform(500, 9000),
            "high_speed_running": rnd.uniform(0, 600),
            "sprint_distance": rnd.uniform(0, 200),
            "high_intensity_distance": rnd.uniform(0, 900),
            "number_of_sprints": rnd.randint(0, 20),
            "number_of_accelerations": rnd.randint(0, 40),
            "number_of_decelerations": rnd.randint(0, 40),
        }
        for aid in athletes
        for ago in rnd.sample(range(50), 15)
        for period in rnd.choice([["Session"], ["A", "B"], ["Session", "1st Half"]])
    ]
    starts = {aid: day(rnd.randint(5, 40)) for aid in athletes}

    async def scenario(batch):
        db = mongomock_motor.AsyncMongoMockClient()["teste"]
        engine = RollingLoadEngine(db)
        await db.gps_data.insert_many([dict(r) for r in rows])
        for aid in athletes:
            for d in sorted({r["date"] for r in rows if r["athlete_id"] == aid})[::2]:
                await engine.update_athlete_metrics(aid, COACH, d)
        if batch:
            await engine.recalculate_many_from_date(COACH, starts)
        else:
            for aid, start in starts.items():
                last = max((r["date"] for r in rows
                            if r["athlete_id"] == aid and r["date"] >= start), default=None)
                current = date.fromisoformat(start)
                while last and str(current) <= last:
                    await engine.update_athlete_metrics(aid, COACH, str(current))
                    current += timedelta(days=1)
        docs = await db.athlete_load_metrics.find({}).to_list(9999)
        return {(d["athlete_id"], d["date"]): {k: v for k, v in d.items() if k not in IGNORED}
                for d in docs}

    one_by_one, batch = asyncio.run(scenario(False)), asyncio.run(scenario(True))
    assert len(batch) > 50
    assert batch == one_by_one
