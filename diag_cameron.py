import requests, json
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
def show(label, value):
    print(label, value)
for k in ("DISCORD_CAMERON_BOT_TOKEN", "DISCORD_CAMERON_CHANNEL_ID", "DISCORD_MORGAN_BOT_TOKEN"):
    v = cfg.get(k, "")
    show(k + " present", bool(v))
    show(k + " length", len(v) if v else 0)
ct = cfg.get("DISCORD_CAMERON_BOT_TOKEN", "")
mt = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
guild = "1559986506989568064"
cam_id = "1566084948269673819"
if ct:
    r = requests.get("https://discord.com/api/v10/users/@me",
        headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("cameron /users/@me", r.status_code)
    if r.status_code == 200:
        j = r.json(); show(" cameron id", j.get("id")); show(" cameron username", j.get("username")); show(" cameron bot", j.get("bot"))
    r = requests.get("https://discord.com/api/v10/users/@me/guilds",
        headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("cameron /users/@me/guilds", r.status_code)
    if r.status_code == 200:
        for g in r.json():
            show("  guild", str(g.get("id")) + " " + str(g.get("name")))
    r = requests.get(f"https://discord.com/api/v10/users/@me/guilds/{guild}/member",
        headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("cameron self guild member", r.status_code)
    if r.status_code == 200:
        show("  member roles", r.json().get("roles"))
    r = requests.get("https://discord.com/api/v10/channels/1559991399871680573",
        headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("cameron channel GET via cameron token", r.status_code)
    r = requests.get(f"https://discord.com/api/v10/applications/{cam_id}/commands",
        headers={"Authorization": "Bot " + ct, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("cameron app commands", r.status_code)
    if r.status_code == 200:
        show("  commands", [c.get("name") for c in r.json()])
if mt:
    r = requests.get(f"https://discord.com/api/v10/guilds/{guild}/members/{cam_id}",
        headers={"Authorization": "Bot " + mt, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    show("morgan lookup cameron guild member", r.status_code)
    if r.status_code == 200:
        show("  member user", r.json().get("user", {}).get("username")); show("  member roles", r.json().get("roles"))
# Gateway state file
try:
    st = json.loads(Path("/app/work/discord-state-cameron.json").read_text())
    show("discord-state-cameron", st)
except Exception as e:
    show("discord-state-cameron error", str(e)[:200])
