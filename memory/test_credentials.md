# Test Credentials

## Main User Account
- Email: contato@loadmanagerpro.com.br
- Password: #UAE2026

## Email verification (6-digit codes) — preview only
- Admin account above is marked email_verified=true in the PREVIEW database only.
- Codes are stored hashed (bcrypt) in collection `email_codes` (fields: email, purpose 'verify'|'reset', code_hash, attempts, used, created_at, expires_at).
- To test without reading the inbox: insert/replace the latest unused code doc's `code_hash` with bcrypt hash of a known code (e.g. "123456"), or set `expires_at` in the past to test expiry.
- Limits: 60s resend cooldown, 5 codes per email+purpose per hour, 5 wrong attempts per code, 15 min validity.
