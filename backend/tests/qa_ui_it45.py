# QA UI helper (it45): `setup` creates TEST_ users for UI flows, `cleanup` deletes them by id + their code docs. Preview DB only
import json, os, sys, uuid
from datetime import datetime
import bcrypt
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv('/app/backend/.env')
db = MongoClient(os.environ.get('MONGO_URL'))[os.environ.get('DB_NAME')]
F = "/tmp/qa_it45_users.json"

if sys.argv[1] == "setup":
    tag = uuid.uuid4().hex[:6]
    out = {"f2": f"test_f2_{tag}@lmp-qa-invalid.com", "f7": f"test_f7_{tag}@lmp-qa-invalid.com"}
    for k, verified in (("f3", False), ("f5", True)):
        e = f"test_{k}_{tag}@lmp-qa-invalid.com"
        uid = db.users.insert_one({"email": e, "name": "TEST_UI", "hashed_password": bcrypt.hashpw(b"TestPass1", bcrypt.gensalt()).decode(),
                                   "created_at": datetime.utcnow(), "registered_devices": [], "email_verified": verified,
                                   "token_version": 0}).inserted_id
        out[k] = e
        out[k + "_id"] = str(uid)
    json.dump(out, open(F, "w"))
    print(json.dumps(out))
else:
    out = json.load(open(F))
    for k in ("f3", "f5"):
        db.users.delete_one({"_id": ObjectId(out[k + "_id"])})
    for k in ("f2", "f7"):  # registered via UI: delete only that exact email's user
        db.users.delete_many({"email": out[k], "name": {"$regex": "^TEST_"}})
    db.email_codes.delete_many({"email": {"$in": [out[k] for k in ("f2", "f3", "f5", "f7")]}})
    print("cleaned")
