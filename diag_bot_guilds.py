import json, urllib.request
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
token = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
def get(path):
    req = urllib.request.Request("https://discord.com/api/v10" + path,
        headers={"Authorization": "Bot " + token}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except Exception as e:
        return str(e)[:200], None
print("me:", get("/users/@me"))
print("guilds:", get("/users/@me/guilds"))
print("guild channels:", get("/guilds/1559986506989568064/channels"))
