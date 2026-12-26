"""Athlete photos are reduced on save. Uses a simulated database only."""
import asyncio
import base64
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["MONGO_URL"] = "mongodb://127.0.0.1:1/teste"
os.environ["DB_NAME"] = "teste"
os.environ.setdefault("JWT_SECRET_KEY", "only-for-local-tests-0123456789abcdef")

mongomock_motor = pytest.importorskip("mongomock_motor")

from PIL import Image  # noqa: E402

from models.shared import AthleteCreate, AthleteUpdate  # noqa: E402
from routes.athletes import routes  # noqa: E402
from utils.athlete_photo import shrink_photo  # noqa: E402

COACH = {"_id": "coach-1"}


def photo(width=1024, height=1024, kind="PNG", mode="RGB", prefix="data:image/jpeg;base64,", **options):
    size = width * height * len(mode)
    image = Image.frombytes(mode, (width, height), os.urandom(size))
    output = io.BytesIO()
    image.save(output, kind, **options)
    return prefix + base64.b64encode(output.getvalue()).decode()


def opened(value):
    return Image.open(io.BytesIO(base64.b64decode(value.split(",", 1)[-1])))


def test_large_png_becomes_small_jpeg():
    before = photo()
    after = shrink_photo(before)
    assert after.startswith("data:image/jpeg;base64,")
    assert opened(after).format == "JPEG" and opened(after).size == (480, 480)
    assert len(after) < len(before) / 5


def test_keeps_proportion_and_phone_rotation():
    exif = Image.Exif()
    exif[0x0112] = 6  # photo taken with the phone upright
    after = shrink_photo(photo(1200, 800, "JPEG", exif=exif))
    assert opened(after).size == (320, 480)


def test_transparent_background_becomes_white():
    image = Image.frombytes("RGB", (900, 900), os.urandom(900 * 900 * 3)).convert("RGBA")
    image.putalpha(0)
    output = io.BytesIO()
    image.save(output, "PNG")
    after = shrink_photo("data:image/png;base64," + base64.b64encode(output.getvalue()).decode())
    assert min(opened(after).getpixel((200, 200))) > 250


@pytest.mark.parametrize("value", [None, "", "data:image/jpeg;base64,AAAA",
                                   "data:image/jpeg;base64," + "A" * 200_000, "https://x/" + "é" * 120_000])
def test_what_cannot_be_reduced_is_kept(value):
    assert shrink_photo(value) == value


def test_saving_again_does_not_degrade():
    once = shrink_photo(photo(kind="JPEG", quality=60))
    smooth = Image.linear_gradient("L").resize((1024, 1024)).convert("RGB")
    output = io.BytesIO()
    smooth.save(output, "BMP")
    reduced = shrink_photo("data:image/bmp;base64," + base64.b64encode(output.getvalue()).decode())
    assert shrink_photo(reduced) == reduced
    assert opened(shrink_photo(once)).size == (480, 480)


def test_routes_store_the_small_photo_and_keep_the_rest(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["teste"]
    monkeypatch.setattr(routes, "db", db)
    big = photo()

    async def flow():
        data = AthleteCreate(name="Teste", birth_date="2000-01-01", position="Goleiro", height=180, photo_base64=big)
        created = await routes.create_athlete(data, COACH)
        first = await db.athletes.find_one({})
        assert created.photo_base64 == first["photo_base64"] and len(first["photo_base64"]) < len(big) / 5
        await routes.update_athlete(created.id, AthleteUpdate(name="Novo"), COACH)
        renamed = await db.athletes.find_one({})
        assert renamed["photo_base64"] == first["photo_base64"] and renamed["height"] == 180
        await routes.update_athlete(created.id, AthleteUpdate(photo_base64=big), COACH)
        assert len((await db.athletes.find_one({}))["photo_base64"]) < len(big) / 5

    asyncio.run(flow())
