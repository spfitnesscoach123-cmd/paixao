# QA repro (it45): forgot-password 2nd call differs for existing (send failed) vs unknown email. Preview DB only
import os, time, uuid
import requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/frontend/.env'); load_dotenv('/app/backend/.env')
API = os.environ.get('EXPO_PUBLIC_BACKEND_URL').rstrip('/') + "/api"
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
ex = f"test_b6x_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
un = f"test_b6u_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
r = requests.post(f"{API}/auth/register", json={"email": ex, "password": "TestPass1", "name": "TEST_B6"})
uid = r.json()["user"]["id"]
try:
    time.sleep(65)  # let the register cooldown pass
    for e in (ex, un):
        print(e[:9], "1st", requests.post(f"{API}/auth/forgot-password", json={"email": e}).status_code)
    time.sleep(3)
    for e in (ex, un):
        d = db.email_codes.find_one({"email": e, "purpose": "reset"}, sort=[("created_at", -1)])
        print(e[:9], "doc used", d["used"], "send_failed", d.get("send_failed"))
        r2 = requests.post(f"{API}/auth/forgot-password", json={"email": e})
        print(e[:9], "2nd", r2.status_code, r2.text)
finally:
    db.users.delete_one({"_id": ObjectId(uid)})
    db.email_codes.delete_many({"email": {"$in": [ex, un]}})
