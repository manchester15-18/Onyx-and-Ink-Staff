import json
from pathlib import Path
for name in ("voice-messages.jsonl", "discord-call-debug.jsonl"):
    path = Path("/app/work") / name
    lines = path.read_text().splitlines()
    print(name, "lines:", len(lines))
    for line in lines[-80:]:
        low = line.lower()
        if "creative" in low or "maya" in low or "mya" in low or "leo" in low:
            print("HIT:", line[:1200])
print("--- recent voice-messages ---")
v = Path("/app/work/voice-messages.jsonl").read_text().splitlines()
for line in v[-30:]:
    print(line[:1000])
print("--- recent debug kinds ---")
d = Path("/app/work/discord-call-debug.jsonl").read_text().splitlines()
for line in d[-40:]:
    print(line[:1000])
