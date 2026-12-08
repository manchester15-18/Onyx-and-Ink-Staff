import requests, collections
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
    "daily-briefs": "1559991390698471621",
    "projects": "1559991392200294496",
}
all_msgs = []
for label, cid in channels.items():
    r = requests.get(f"https://discord.com/api/v10/channels/{cid}/messages?limit=100",
        headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"}, timeout=15)
    if r.status_code != 200:
        print(label, "ERR", r.status_code); continue
    for m in r.json():
        a = m.get("author", {})
        all_msgs.append((label, m.get("id"), a.get("username"), a.get("bot"), (m.get("content") or "")[:300]))
# Duplicates: same author + same content, in same channel, different IDs
print("=== SAME-CHANNEL DUPLICATES (same author+content) ===")
groups = collections.defaultdict(list)
for label, mid, user, bot, content in all_msgs:
    groups[(label, user, content)].append(mid)
for key, ids in groups.items():
    if len(ids) > 1:
        print(key[0], key[1], "x", len(ids), ids, ":", key[2][:150])
print()
print("=== SAME CONTENT IN MULTIPLE CHANNELS (author+content) ===")
groups2 = collections.defaultdict(list)
for label, mid, user, bot, content in all_msgs:
    groups2[(user, content)].append((label, mid))
for key, lst in groups2.items():
    chans = set(c for c, _ in lst)
    if len(chans) > 1 and len(lst) > 1:
        print(key[0], chans, lst, ":", key[1][:150])
print()
print("=== BOT MESSAGES, newest 60, chronologically ===")
# Discord IDs are roughly time-ordered; sort by ID
bot_msgs = [x for x in all_msgs if x[3]]
bot_msgs.sort(key=lambda x: int(x[1]))
for label, mid, user, bot, content in bot_msgs[-60:]:
    print(mid, label, user, ":", content[:200].replace("\n", " | "))
