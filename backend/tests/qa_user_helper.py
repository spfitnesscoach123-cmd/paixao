# QA helper: create (or delete) a legacy user without email_verified field (preview DB only)
import os, sys
from datetime import datetime
import bcrypt
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
action, email = sys.argv[1], sys.argv[2]
if action == "create":
    r = db.users.insert_one({"email": email, "name": "TEST_Legacy UI", "created_at": datetime.utcnow(),
                             "hashed_password": bcrypt.hashpw(b"Legacy1", bcrypt.gensalt()).decode(),
                             "registered_devices": []})
    print("created", r.inserted_id)
elif action == "delete":
    print("users", db.users.delete_one({"email": email}).deleted_count,
          "codes", db.email_codes.delete_many({"email": email}).deleted_count)
elif action == "show":
    u = db.users.find_one({"email": email}, {"hashed_password": 0})
    print(u)
    for d in db.email_codes.find({"email": email}, {"code_hash": 0}):
        print(d)
