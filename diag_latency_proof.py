import base64, json, os, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path("/app")
from staff.voice import _gemini_api_key, load_profiles
GEM = _gemini_api_key(ROOT)
GROQ = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "")

TRANSCRIPT = "Just confirming where we are on the November 1st launch."
PROMPT = ("You are Morgan, Chief Operating Officer of Onyx & Ink, speaking in a live voice call with James, the CEO. "
          "Keep your reply short and conversational, plain spoken text, no formatting, no lists, under 60 words unless asked for more. "
          "Address them by first name when natural. Answer directly.\n\nThey said: " + TRANSCRIPT)

def gemini_stream(model, thinking=None, sentence_timeout=30):
    body = {"contents": [{"parts": [{"text": PROMPT}]}],
            "generationConfig": {"temperature": 0.7, "maxOutputTokens": 200}}
    if thinking:
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":streamGenerateContent?alt=sse",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": GEM}, method="POST")
    t0 = time.monotonic(); first = None; first_sent = None; chunks = 0; chars = 0; finish = None; text = ""
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload.startswith("{"):
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                chunks += 1
                cand = (obj.get("candidates") or [{}])[0]
                if cand.get("finishReason"):
                    finish = cand["finishReason"]
                parts = (cand.get("content") or {}).get("parts") or []
                for part in parts:
                    piece = part.get("text", "")
                    if piece:
                        if first is None:
                            first = time.monotonic() - t0
                        text += piece; chars += len(piece)
                        if first_sent is None and any(p in text for p in ".!?"):
                            # first sentence boundary with following space or end
                            import re
                            if re.search(r"[.!?]\s", text) or text.rstrip().endswith((".", "!", "?")):
                                first_sent = time.monotonic() - t0
    except urllib.error.HTTPError as e:
        print("  HTTP", e.code, e.read()[:200])
        return
    print("  chunks=%d chars=%d first_token=%.2fs first_sentence=%.2fs total=%.2fs finish=%s" % (chunks, chars, first or -1, first_sent or -1, time.monotonic()-t0, finish))
    print("  TEXT:", repr(text))

def gemini_nonstream(model):
    body = {"contents": [{"parts": [{"text": PROMPT}]}],
            "generationConfig": {"temperature": 0.7, "maxOutputTokens": 200}}
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": GEM}, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print("  HTTP", e.code, e.read()[:200]); return
    parts = ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts)
    print("  total=%.2fs chars=%d TEXT=%r" % (time.monotonic()-t0, len(text), text))

def groq_stream():
    if not GROQ or not GROQ_MODEL:
        print("  SKIP: no Groq key/model in env"); return
    body = {"model": GROQ_MODEL, "messages": [{"role": "system", "content": "You are Morgan, Chief Operating Officer of Onyx & Ink, in a live voice call with James, the CEO. Keep replies short and conversational, plain spoken text, no formatting, no lists, under 60 words unless asked for more. Answer directly, most important sentence first."},
             {"role": "user", "content": TRANSCRIPT}],
            "temperature": 0.7, "max_tokens": 200, "stream": True}
    req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + GROQ}, method="POST")
    t0 = time.monotonic(); first = None; first_sent = None; chunks = 0; text = ""
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content", "")
                if delta:
                    chunks += 1
                    if first is None:
                        first = time.monotonic() - t0
                    text += delta
                    if first_sent is None and (". " in text or "? " in text or "! " in text):
                        first_sent = time.monotonic() - t0
    except urllib.error.HTTPError as e:
        print("  HTTP", e.code, e.read()[:300]); return
    print("  chunks=%d chars=%d first_token=%.2fs first_sentence=%.2fs total=%.2fs" % (chunks, len(text), first or -1, first_sent or -1, time.monotonic()-t0))
    print("  TEXT:", repr(text))

def tts_stream(model, sentence):
    voice_id = load_profiles(ROOT)["Morgan"].get("gemini_voice_id") or ""
    body = {"contents": [{"parts": [{"text": sentence}]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"voice": voice_id}}}}
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":streamGenerateContent?alt=sse",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": GEM}, method="POST")
    t0 = time.monotonic(); first = None; chunks = 0; pcm = 0; finish = None
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload.startswith("{"):
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                cand = (obj.get("candidates") or [{}])[0]
                if cand.get("finishReason"):
                    finish = cand["finishReason"]
                parts = (cand.get("content") or {}).get("parts") or []
                for part in parts:
                    blob = part.get("inlineData")
                    if blob and blob.get("data"):
                        chunks += 1
                        if first is None:
                            first = time.monotonic() - t0
                        pcm += len(base64.b64decode(blob["data"]))
    except urllib.error.HTTPError as e:
        print("  HTTP", e.code, e.read()[:300]); return
    print("  chunks=%d pcm_bytes=%d first_chunk=%.2fs total=%.2fs finish=%s" % (chunks, pcm, first or -1, time.monotonic()-t0, finish))

print("A nonstream 3.8-flash:"); gemini_nonstream("gemini-3.8-flash")
print("B stream 3.8-flash (current cascade):"); gemini_stream("gemini-3.8-flash")
print("C stream 3.5-flash-lite MINIMAL:"); gemini_stream("gemini-3.5-flash-lite", "MINIMAL")
print("D stream 3.8-flash LOW:"); gemini_stream("gemini-3.8-flash", "LOW")
print("E Groq stream (env model):"); groq_stream()
print("F TTS stream flash-lite-tts, sentence 'We are on track for the November 1st launch, James.':")
tts_stream("gemini-3.8-flash-lite-tts", "We are on track for the November 1st launch, James.")
print("G TTS stream flash-tts, same sentence:")
tts_stream("gemini-3.8-flash-tts", "We are on track for the November 1st launch, James.")
