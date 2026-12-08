from pathlib import Path
from staff.voice import _gemini_synthesize_chunk, _gemini_api_key
print("key present:", bool(_gemini_api_key(Path("/app"))))
for agent, vid in [("Avery", "voice_aho1ngj4ul5p"), ("Morgan", "voice_tmaxr1l2l0kt")]:
    try:
        wav, dur = _gemini_synthesize_chunk(Path("/app"), vid, "Hey James, this is a voice test.")
        print(agent, "OK wav bytes:", len(wav), "duration:", dur)
    except Exception as e:
        print(agent, "FAILED:", str(e)[:500])
