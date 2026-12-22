# PROMPT 4 UI helper: create (mk) / delete (rm) one verified TEST_P4 user for the web UI test; snapshot admin devices.
import json
import os
import sys
import uuid
from datetime import datetime, timedelta

import bcrypt
import requests
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/frontend/.env')
load_dotenv('/app/backend/.env')
API = os.environ.get('EXPO_PUBLIC_BACKEND_URL').rstrip('/') + "/api"
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
STATE_FILE = "/tmp/p4_ui_user.json"
ADMIN_EMAIL = "contato@loadmanagerpro.com.br"


def mk():
    email = f"test_p4_ui_{uuid.uuid4().hex[:8]}@lmp-qa-invalid.com"
    pw = "TestPass1"
    r = requests.post(f"{API}/auth/register", json={"email": email, "password": pw, "name": "TEST_P4 UI"}, timeout=30)
    r.raise_for_status()
    d = r.json()
    h = bcrypt.hashpw(b"123456", bcrypt.gensalt()).decode()
    doc = db.email_codes.find_one({"email": d["user"]["email"], "purpose": "verify", "used": False},
                                  sort=[("created_at", -1)])
    if doc:
        db.email_codes.update_one({"_id": doc["_id"]}, {"$set": {"code_hash": h}})
    else:
        now = datetime.utcnow()
        db.email_codes.insert_one({"email": d["user"]["email"], "purpose": "verify", "code_hash": h, "attempts": 0,
                                   "used": False, "created_at": now, "expires_at": now + timedelta(minutes=15)})
    c = requests.post(f"{API}/auth/confirm-email", json={"code": "123456"},
                      headers={"Authorization": f"Bearer {d['access_token']}"}, timeout=30)
    c.raise_for_status()
    admin = db.users.find_one({"email": ADMIN_EMAIL})
    st = {"id": d["user"]["id"], "email": d["user"]["email"], "pw": pw, "role": c.json().get("role"),
          "admin_devices": [x.get("device_id") for x in admin.get("registered_devices", [])],
          "admin_subs": db.subscriptions.count_documents({"user_id": str(admin["_id"])})}
    json.dump(st, open(STATE_FILE, "w"))
    print(json.dumps({k: v for k, v in st.items() if k != "pw"}))


def rm():
    st = json.load(open(STATE_FILE))
    db.subscriptions.delete_many({"user_id": st["id"]})
    db.email_codes.delete_many({"email": st["email"]})
    db.users.delete_one({"_id": ObjectId(st["id"])})
    admin = db.users.find_one({"email": ADMIN_EMAIL})
    added = [x.get("device_id") for x in admin.get("registered_devices", []) if x.get("device_id") not in st["admin_devices"]]
    for dev in added:
        db.users.update_one({"_id": admin["_id"]}, {"$pull": {"registered_devices": {"device_id": dev}}})
    print(json.dumps({"removed_admin_devices": len(added),
                      "admin_subs_now": db.subscriptions.count_documents({"user_id": str(admin["_id"])}),
                      "admin_subs_before": st["admin_subs"],
                      "user_left": db.users.count_documents({"email": st["email"]})}))


if __name__ == "__main__":
    {"mk": mk, "rm": rm}[sys.argv[1]]()
