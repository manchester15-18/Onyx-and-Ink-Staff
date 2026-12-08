import requests, json
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
guild = "1559986506989568064"
H = {"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}
# Role permissions
r = requests.get(f"https://discord.com/api/v10/guilds/{guild}/roles", headers=H, timeout=15)
print("roles", r.status_code)
if r.status_code == 200:
    for role in r.json():
        print(" ", role.get("name"), role.get("id"), "perms", role.get("permissions"))
# Try a low-risk topic patch on staff-floor first
staff = "1559991379428515943"
topic = "General chat for the whole team. Say an agent's name to talk to just them, or say everyone for all four agents. James (CEO) and Jaunee (VP) only."
r = requests.patch(f"https://discord.com/api/v10/channels/{staff}", headers={**H, "Content-Type": "application/json"},
                   json={"topic": topic}, timeout=15)
print("staff-floor topic patch", r.status_code, r.text[:400])
