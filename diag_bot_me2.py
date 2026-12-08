import json, requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
for ua in ["OnyxAndInkStaff/1.0", "python-requests/2.0"]:
    r = requests.get("https://discord.com/api/v10/users/@me",
        headers={"Authorization": "Bot " + token, "User-Agent": ua}, timeout=15)
    print(ua, r.status_code, r.text[:200])
