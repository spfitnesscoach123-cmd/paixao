# QA helper: for EMAIL/PURPOSE keep one usable code 123456 (inserts a doc when provider-failed docs leave none; patches new ones). Preview DB only
import os, sys, time
from datetime import datetime, timedelta
import bcrypt
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
email, purpose = sys.argv[1], sys.argv[2]
end = time.time() + int(sys.argv[3] if len(sys.argv) > 3 else 150)
mode = sys.argv[4] if len(sys.argv) > 4 else "wait"  # "now" = insert immediately
h = bcrypt.hashpw(b"123456", bcrypt.gensalt()).decode()
patched = set()
while time.time() < end:
    q = {"email": email, "purpose": purpose}
    unused = list(db.email_codes.find({**q, "used": False, "code_hash": {"$ne": None}}))
    for d in unused:
        if d["_id"] not in patched:
            db.email_codes.update_one({"_id": d["_id"]}, {"$set": {"code_hash": h}})
            patched.add(d["_id"])
            print("patched", d["_id"], flush=True)
    n = db.email_codes.count_documents(q)
    if mode == "after2" and n >= 2 and not patched:
        time.sleep(3)  # let the screen show the real send status first
    if not unused and (mode == "now" or (mode == "after2" and n >= 2) or (mode == "wait" and n)):
        now = datetime.utcnow()
        r = db.email_codes.insert_one({**q, "code_hash": h, "attempts": 0, "used": False, "created_at": now,
                                       "expires_at": now + timedelta(minutes=15), "qa_injected": True})
        patched.add(r.inserted_id)
        print("inserted", r.inserted_id, flush=True)
        if mode == "now":
            break
    time.sleep(0.4)
