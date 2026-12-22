# QA observations (iteration 44): verify-screen auto-send invalidates an already delivered code; register password length
import os, uuid
from datetime import datetime, timedelta
import bcrypt, requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/frontend/.env'); load_dotenv('/app/backend/.env')
API = os.environ['EXPO_PUBLIC_BACKEND_URL'].rstrip('/') + '/api'
db = MongoClient(os.environ['MONGO_URL'])[os.environ['DB_NAME']]
made = []
try:
    email = f"test_obs_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_obs"})
    made.append(email); tok = r.json()["access_token"]; H = {"Authorization": f"Bearer {tok}"}
    # code A really delivered 2 minutes ago (user has it in the inbox)
    t = datetime.utcnow() - timedelta(minutes=2)
    db.email_codes.insert_one({"email": email, "purpose": "verify", "code_hash": bcrypt.hashpw(b"123456", bcrypt.gensalt()).decode(),
                               "attempts": 0, "used": False, "created_at": t, "expires_at": t + timedelta(minutes=15)})
    # verify-code screen remount (app restart / web reload) silently calls send-verification-code
    s = requests.post(f"{API}/auth/send-verification-code", headers=H)
    print("auto-send on remount:", s.status_code, s.text)
    c = requests.post(f"{API}/auth/confirm-email", json={"code": "123456"}, headers=H)
    print("confirm with code A from inbox:", c.status_code, c.text)
    # backend password length on register
    e2 = f"test_obs_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
    r2 = requests.post(f"{API}/auth/register", json={"email": e2, "password": "1", "name": "TEST_obs"})
    made.append(e2)
    print("register with 1-char password:", r2.status_code)
finally:
    for e in made:
        db.users.delete_one({"email": e}); db.email_codes.delete_many({"email": e})
