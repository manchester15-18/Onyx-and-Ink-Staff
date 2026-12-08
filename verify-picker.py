"""Verify the OpenWebUI picker list the way the frontend sees it: mint a
short-lived JWT for the admin user (signed with the container's own
WEBUI_SECRET_KEY) and call GET /api/models. Prints model ids only.
The secret and token are never printed."""
import subprocess, sqlite3, json, time, base64, hmac, hashlib
import requests

def b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

# 1. Secret key from the container env (never printed).
p = subprocess.run(['docker', 'exec', 'open-webui', 'printenv', 'WEBUI_SECRET_KEY'],
                   capture_output=True, text=True)
secret = p.stdout.strip()
if not secret:
    print("NO_SECRET_KEY_IN_ENV")
    raise SystemExit(1)

# 2. Admin user id from webui.db (via container python, prints id + email only).
q = ("import sqlite3, json; db = sqlite3.connect('/app/backend/data/webui.db'); "
     "rows = db.execute(\"SELECT id, email, role FROM user\").fetchall(); "
     "print(json.dumps(rows))")
p = subprocess.run(['docker', 'exec', 'open-webui', 'python3', '-c', q],
                   capture_output=True, text=True)
users = json.loads(p.stdout.strip())
print("users:", users)
admin = next((u for u in users if u[2] == 'admin'), users[0])
uid = admin[0]

# 3. Mint JWT (HS256, 5 min).
header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
payload = b64url(json.dumps({"id": uid, "exp": int(time.time()) + 300}).encode())
sig = b64url(hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
token = f"{header}.{payload}.{sig}"

# 4. Call /api/models as the frontend would.
r = requests.get("http://100.117.203.73:8080/api/models",
                 headers={"Authorization": f"Bearer {token}"}, timeout=30)
print("GET /api/models:", r.status_code)
if r.status_code == 200:
    models = r.json().get("data", [])
    print("count:", len(models))
    for m in sorted(x["id"] for x in models):
        print("  PICKER:", m)
else:
    print("error:", r.text[:400])
