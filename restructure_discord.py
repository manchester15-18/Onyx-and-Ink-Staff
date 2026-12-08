"""Discord restructure execution script (v13.3 plan, approved Oct 31, 2026).

Run ONLY after Manage Channels is granted to at least Morgan's role.
No deletions, no channel ID changes, so agent routing keeps working.
Usage in container: python restructure_discord.py
Logs every PATCH/POST with its HTTP status; stops on first 403/401.
"""
import requests, sys, time
from dotenv import dotenv_values
from pathlib import Path

cfg = dotenv_values(Path("/app/.env"))
TOKEN = cfg.get("DISCORD_MORGAN_BOT_TOKEN", "")
GUILD = cfg.get("DISCORD_GUILD_ID", "1559986506989568064")
H = {"Authorization": "Bot " + TOKEN, "User-Agent": "OnyxAndInkStaff/1.0"}
API = "https://discord.com/api/v10"

def call(method, path, payload=None):
    r = requests.request(method, API + path, headers={**H, "Content-Type": "application/json"},
                         json=payload, timeout=20)
    print(method, path, r.status_code, (r.text or "")[:200])
    if r.status_code in (401, 403):
        print("STOP: permission blocked. Grant Manage Channels and retry.")
        sys.exit(2)
    if not r.ok:
        print("STOP: non-OK response.")
        sys.exit(1)
    return r.json() if r.content else {}

def main():
    # Categories: rename existing, create Agents
    call("PATCH", "/channels/1559991377696129145", {"name": "Staff HQ", "position": 0})
    call("PATCH", "/channels/1559986508000133181", {"name": "Voice", "position": 2})
    call("PATCH", "/channels/1559986508000133180", {"name": "Welcome", "position": 3})
    agents = call("POST", f"/guilds/{GUILD}/channels", {"name": "Agents", "type": 4, "position": 1})
    agents_id = agents.get("id")
    print("Agents category id:", agents_id)
    # Moves + renames + topics, in category order
    moves = [
        ("1559991379428515943", {"parent_id": "1559991377696129145", "position": 0,
            "topic": "General chat for the whole team. Say an agent's name to talk to just them, or say everyone for all four agents. James (CEO) and Jaunee (VP) only."}),
        ("1559991381315944509", {"parent_id": "1559991377696129145", "position": 1,
            "topic": "Task intake and fallback. Answered by Morgan unless an agent is named."}),
        ("1559991390698471621", {"parent_id": "1559991377696129145", "position": 2,
            "topic": "Morgan's daily brief, posted here each morning. Discuss it in staff-floor."}),
        ("1559991392200294496", {"parent_id": "1559991377696129145", "position": 3,
            "topic": "Project threads live here. Start a project in staff-floor, discussion moves to its thread."}),
        ("1559991393907118143", {"parent_id": agents_id, "position": 0,
            "topic": "1:1 with Morgan, Chief Operating Officer. Operations, launch checklist, decisions, daily briefs."}),
        ("1559991395849347155", {"parent_id": agents_id, "position": 1,
            "topic": "1:1 with Avery, Marketing Lead. Designs, mockups, tumblers, marketing, launch assets."}),
        ("1559991398571442236", {"parent_id": agents_id, "position": 2,
            "topic": "1:1 with Jordan, IT and Storefront Lead. Website, storefront, site bugs, audits."}),
        ("1559991399871680573", {"parent_id": agents_id, "position": 3,
            "topic": "1:1 with Cameron, Legal and HR Lead. Policies, refunds, HR, launch policy."}),
        ("1559986508000133182", {"name": "welcome", "parent_id": "1559986508000133180", "position": 0,
            "topic": "Welcome. Agents do not live here. Go to staff-floor for the team, or an agent's own channel for 1:1."}),
        ("1559986508000133183", {"parent_id": "1559986508000133181", "position": 0}),
    ]
    for cid, payload in moves:
        call("PATCH", f"/channels/{cid}", payload)
        time.sleep(0.3)
    huddle = call("POST", f"/guilds/{GUILD}/channels",
                  {"name": "agent-huddle", "type": 2, "parent_id": "1559986508000133181", "position": 1})
    print("Agent Huddle voice channel id:", huddle.get("id"))
    # Welcome message (after rename, channel id unchanged)
    call("POST", "/channels/1559986508000133182/messages",
         {"content": "Welcome to Onyx & Ink staff. The agents live in #staff-floor for the whole team, and in their own channels for 1:1: Morgan (operations), Avery (designs), Jordan (site), Cameron (policy). Voice: General for calls with James, agent-huddle for agents discussing work on their own.",
          "allowed_mentions": {"parse": []}})
    print("RESTRUCTURE DONE. Huddle id above is for future autonomous-join default, not switched yet.")

if __name__ == "__main__":
    main()
