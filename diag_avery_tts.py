import json
lines = open("/app/work/discord-call-debug.jsonl").read().splitlines()
for line in lines:
    try:
        obj = json.loads(line)
    except Exception:
        continue
    if obj.get("agent") == "Avery" and obj.get("kind") in ("cascade_stream_done", "cascade_first_audio", "tts_stream", "post_greeting", "voice_tool_turn", "voice_tool_posted"):
        print(line[:1200])
print("--- last cascade_stream_done any agent ---")
done = [json.loads(l) for l in lines if json.loads(l).get("kind") == "cascade_stream_done"]
for obj in done[-10:]:
    print(obj)
