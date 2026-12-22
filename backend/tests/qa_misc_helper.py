# QA helper: remove leftover email_codes for QA-only domain + run one delivered@resend.dev registration check
import os, sys, time, uuid
import requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env'); load_dotenv('/app/frontend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
API = os.environ.get('EXPO_PUBLIC_BACKEND_URL').rstrip('/') + "/api"
if sys.argv[1] == "cleanup":
    emails = db.email_codes.distinct("email", {"email": {"$regex": "@lmp-qa-invalid\\.com$"}})
    left = [e for e in emails if not db.users.find_one({"email": e})]
    print("deleted codes", db.email_codes.delete_many({"email": {"$in": left}}).deleted_count)
elif sys.argv[1] == "deliver":
    email = f"delivered+lmpqa{uuid.uuid4().hex[:6]}@resend.dev"
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": "TestPass1", "name": "TEST_Deliver"})
    print("register", r.status_code, r.json().get("user", {}).get("email_verified"))
    print("ID", r.json()["user"]["id"], email)
