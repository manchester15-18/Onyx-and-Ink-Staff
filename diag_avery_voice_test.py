from pathlib import Path
from staff.discord_voice import stream_tts_pcm_chunks, _LAST_TTS_STREAM
from staff.voice import speak
for agent in ("Avery", "Morgan"):
    try:
        chunks = list(stream_tts_pcm_chunks(Path("/app"), agent, "Hey James, this is a voice test."))
        print(agent, "stream chunks:", len(chunks), "bytes:", sum(len(c) for c in chunks), "last:", _LAST_TTS_STREAM)
    except Exception as e:
        print(agent, "stream FAILED:", str(e)[:300])
    try:
        out = speak(Path("/app"), agent, "Hey James, this is a voice test.")
        print(agent, "speak ok, provider:", out.get("provider"), "duration:", out.get("duration_seconds"))
    except Exception as e:
        print(agent, "speak FAILED:", str(e)[:300])
