import requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
guild = "1559986506989568064"
mt = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
# Correct Cameron id from /users/@me
real_cam = "1566084948249673819"
wrong_cam = "1566084948269673819"
for label, uid in [("real", real_cam), ("wrong-in-some-notes", wrong_cam)]:
    r = requests.get(f"https://discord.com/api/v10/guilds/{guild}/members/{uid}",
        headers={"Authorization": "Bot " + mt, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    print("morgan lookup", label, uid, r.status_code)
    if r.status_code == 200:
        print("  user", r.json().get("user", {}).get("username"), "roles", r.json().get("roles"))
# All bots /users/@me vs code maps
for agent in ("MORGAN", "AVERY", "JORDAN", "CAMERON"):
    tok = cfg.get(f"DISCORD_{agent}_BOT_TOKEN", "")
    if not tok:
        print(agent, "no token"); continue
    r = requests.get("https://discord.com/api/v10/users/@me",
        headers={"Authorization": "Bot " + tok, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    j = r.json() if r.status_code == 200 else {}
    print(agent, r.status_code, j.get("id"), j.get("username"))
# Cameron app commands with correct app id
ct = cfg.get("DISCORD_CAMERON_BOT_TOKEN", "")
r = requests.get(f"https://discord.com/api/v10/applications/{real_cam}/commands",
    headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
print("cameron app commands correct id", r.status_code, [c.get("name") for c in r.json()] if r.status_code == 200 else r.text[:200])
# Code maps
from staff.discord_bridge import STAFF_BOT_IDS, DISCORD_SPEAKERS_BY_ID
print("bridge STAFF_BOT_IDS", STAFF_BOT_IDS)
print("bridge SPEAKERS ids", list(DISCORD_SPEAKERS_BY_ID.keys()))
from staff.discord_voice import STAFF_BOT_IDS as V_IDS, VOICE_SPEAKERS_BY_ID
print("voice STAFF_BOT_IDS", V_IDS)
print("voice SPEAKERS ids", list(VOICE_SPEAKERS_BY_ID.keys()))
