import requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
channels = {
    "staff-floor": "1559991379428515943",
    "morgan": "1559991393907118143",
}
for label, cid in channels.items():
    r = requests.get("https://discord.com/api/v10/channels/" + cid + "/messages?limit=20",
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    print(label, r.status_code)
    if r.status_code == 200:
        for m in r.json():
            author = m.get("author", {})
            print(" ", m.get("id"), author.get("username"), author.get("id"), ":", (m.get("content") or "")[:300].replace("\n", " | "))
