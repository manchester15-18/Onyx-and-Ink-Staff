import json, os, urllib.request
from dotenv import dotenv_values
from pathlib import Path
cfg = dotenv_values(Path("/app/.env"))
for agent in ["MORGAN", "AVERY"]:
    token = cfg.get("DISCORD_" + agent + "_BOT_TOKEN", "")
    print(agent, "token present:", bool(token))
    if not token:
        continue
    for cid, label in [("1559991379428515943", "staff-floor"), ("1559991393907118143", "morgan-channel")]:
        req = urllib.request.Request("https://discord.com/api/v10/channels/" + cid,
            headers={"Authorization": "Bot " + token}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                obj = json.loads(resp.read())
            print(" ", label, "GET ok, type=", obj.get("type"), "name=", obj.get("name"), "overwrites=", [(o.get("id"), o.get("type"), o.get("allow"), o.get("deny")) for o in obj.get("permission_overwrites", [])])
        except Exception as e:
            print(" ", label, "GET failed:", str(e)[:200])
