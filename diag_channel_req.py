import requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
for cid, label in [("1559991379428515943", "staff-floor"), ("1559991393907118143", "morgan-channel"), ("1559986508000133183", "general-voice")]:
    r = requests.get("https://discord.com/api/v10/channels/" + cid,
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    print(label, r.status_code, r.text[:300])
print("guilds:", requests.get("https://discord.com/api/v10/users/@me/guilds",
    headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15).text[:300])
