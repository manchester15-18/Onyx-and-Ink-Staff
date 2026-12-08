import glob, os, time
import requests
from pathlib import Path
GROQ = os.environ.get("GROQ_API_KEY", "")
# real turn wavs from live calls, in container
files = sorted(glob.glob("/app/work/discord-call-audio/turn-morgan-*.wav"))[-3:]
print("files:", files)
for path in files:
    for model in ["whisper-large-v3-turbo"]:
        t0 = time.monotonic()
        try:
            with open(path, "rb") as f:
                r = requests.post("https://api.groq.com/openai/v1/audio/transcriptions",
                                  headers={"Authorization": "Bearer " + GROQ},
                                  files={"file": (os.path.basename(path), f, "audio/wav")},
                                  data={"model": model, "response_format": "json"},
                                  timeout=30)
            print(path.split("/")[-1], model, r.status_code, "%.2fs" % (time.monotonic()-t0), r.text[:300])
        except Exception as e:
            print(path, "ERROR", type(e).__name__, str(e)[:200])
# also time the current Gemini STT path on the same file for comparison
from staff.voice import transcribe
for path in files[-1:]:
    t0 = time.monotonic()
    try:
        txt = transcribe(Path("/app"), Path(path).read_bytes(), ".wav")
        print("gemini STT", path.split("/")[-1], "%.2fs" % (time.monotonic()-t0), repr(txt))
    except Exception as e:
        print("gemini STT ERROR", type(e).__name__, str(e)[:200])
