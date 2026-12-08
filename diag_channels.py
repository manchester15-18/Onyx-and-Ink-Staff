import requests, json
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
guild = cfg.get("DISCORD_GUILD_ID", "1559986506989568064")
r = requests.get(f"https://discord.com/api/v10/guilds/{guild}/channels",
    headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
print("status", r.status_code)
if r.status_code != 200:
    print(r.text[:500]); raise SystemExit
channels = r.json()
print("count", len(channels))
for c in sorted(channels, key=lambda x: (x.get("parent_id") or "", x.get("position", 0))):
    print(c.get("id"), "type", c.get("type"), "parent", c.get("parent_id"), "pos", c.get("position"), "name", c.get("name"), "topic", (c.get("topic") or "")[:120])
print("--- env channel keys ---")
for k, v in cfg.items():
    if "CHANNEL" in k or "GUILD" in k:
        print(k, v)
# Guild info
r2 = requests.get(f"https://discord.com/api/v10/guilds/{guild}",
    headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
print("guild", r2.status_code, r2.json().get("name") if r2.status_code==200 else r2.text[:300])
# Roles
r3 = requests.get(f"https://discord.com/api/v10/guilds/{guild}/roles",
    headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
print("roles", r3.status_code)
if r3.status_code==200:
    for role in r3.json():
        print(" role", role.get("id"), role.get("name"), "pos", role.get("position"))
