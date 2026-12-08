import requests
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
channels = {
    "staff-floor": "1559991379428515943",
    "cameron": "1559991399871680573",
    "jordan": "1559991398571442236",
    "morgan": "1559991393907118143",
    "avery": "1559991395849347155",
    "agent-requests": "1559991381315944509",
}
for label, cid in channels.items():
    r = requests.get(f"https://discord.com/api/v10/channels/{cid}/messages?limit=30",
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    print("===", label, r.status_code)
    if r.status_code == 200:
        msgs = list(reversed(r.json()))
        for m in msgs:
            a = m.get("author", {})
            print(m.get("id"), a.get("username"), a.get("id"), ":", (m.get("content") or "")[:400].replace("\n", " | "))
# Follower file
try:
    print("=== follower file ===")
    print(Path("/app/work/discord-follower.json").read_text()[:2000])
except Exception as e:
    print("follower error", e)
