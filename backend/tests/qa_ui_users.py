# QA helper for UI tests: create TEST_ users (unverified / verified) or delete them by email (preview DB only)
import os, sys
from datetime import datetime
import bcrypt
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
action = sys.argv[1]
if action == "create":
    email, verified = sys.argv[2], sys.argv[3] == "1"
    r = db.users.insert_one({"email": email, "name": "TEST_UI", "created_at": datetime.utcnow(),
                             "hashed_password": bcrypt.hashpw(b"TestPass1", bcrypt.gensalt()).decode(),
                             "registered_devices": [], "email_verified": verified, "token_version": 0})
    print("created", r.inserted_id)
elif action == "delete":
    for email in sys.argv[2:]:
        print(email, "users", db.users.delete_one({"email": email}).deleted_count,
              "codes", db.email_codes.delete_many({"email": email}).deleted_count)
