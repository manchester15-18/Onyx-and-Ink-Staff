import base64, json, time, urllib.error, urllib.request
from pathlib import Path
from staff.voice import _gemini_api_key
GEM = _gemini_api_key(Path("/app"))
wav = Path("/app/work/discord-call-audio/turn-morgan-1793491238.wav").read_bytes()
for model, thinking in [("gemini-3.8-flash", None), ("gemini-3.5-flash-lite", "MINIMAL"), ("gemini-3.8-flash", "LOW")]:
    body = {"contents": [{"parts": [{"text": "Transcribe the spoken English in this audio exactly. Output ONLY the spoken words, nothing else. No emojis, no invented words, no commentary. If there is no clear speech, output exactly: [no speech]"},
             {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode()}}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 256}}
    if thinking:
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": GEM}, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read())
        parts = ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts).strip()
        print(model, thinking, "%.2fs" % (time.monotonic()-t0), repr(text))
    except urllib.error.HTTPError as e:
        print(model, thinking, "HTTP", e.code, e.read()[:200])
