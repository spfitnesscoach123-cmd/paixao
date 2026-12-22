# QA helper: wait for a code doc for EMAIL/PURPOSE and set its hash to 123456 (preview DB only)
import os, sys, time
import bcrypt
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
email, purpose = sys.argv[1], sys.argv[2]
seen = set()
end = time.time() + int(sys.argv[3] if len(sys.argv) > 3 else 150)
h = bcrypt.hashpw(b"123456", bcrypt.gensalt()).decode()
while time.time() < end:
    for d in db.email_codes.find({"email": email, "purpose": purpose, "used": False, "code_hash": {"$ne": None}}):
        if d["_id"] not in seen:
            db.email_codes.update_one({"_id": d["_id"]}, {"$set": {"code_hash": h}})
            seen.add(d["_id"])
            print("patched", d["_id"], flush=True)
    time.sleep(0.5)
