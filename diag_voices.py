import json
from pathlib import Path
try:
    data = json.loads(Path("/app/work/agent-voices.json").read_text())
    print(type(data))
    print(json.dumps(data, indent=2)[:3000])
except Exception as e:
    print("ERR", e)
from staff.voice import load_profiles
profiles = load_profiles(Path("/app"))
for agent, prof in profiles.items():
    print(agent, prof.get("gemini_voice_id"), prof.get("provider"), prof.get("model"))
