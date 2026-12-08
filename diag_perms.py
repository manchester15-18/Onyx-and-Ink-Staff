import requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
guild = "1559986506989568064"
for bot_id, label in [("1566084731571933294","Morgan"),("1566084814824538333","Avery"),("1559988287333203970","Jordan"),("1566084948269673819","Cameron")]:
    r = requests.get(f"https://discord.com/api/v10/guilds/{guild}/members/{bot_id}",
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    print(label, r.status_code, r.json().get("roles") if r.status_code==200 else r.text[:200], "perms", r.json().get("permissions") if r.status_code==200 else "")
# Channel overwrites for key channels
for cid, label in [("1559986508000133182","general"),("1559991379428515943","staff-floor"),("1559991393907118143","morgan"),("1559986508000133183","General voice")]:
    r = requests.get(f"https://discord.com/api/v10/channels/{cid}",
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    j = r.json() if r.status_code==200 else {}
    print(label, r.status_code, "overwrites", j.get("permission_overwrites"), "nsfw", j.get("nsfw"), "bitrate", j.get("bitrate"), "user_limit", j.get("user_limit"))
