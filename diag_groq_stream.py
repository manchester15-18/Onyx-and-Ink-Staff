import json, os, time, re
import requests
GROQ = os.environ.get("GROQ_API_KEY", "")
MODEL = os.environ.get("GROQ_MODEL", "")
for reasoning in ["none", None]:
    body = {"model": MODEL, "messages": [{"role": "system", "content": "You are Morgan, Chief Operating Officer of Onyx & Ink, in a live voice call with James, the CEO. Keep replies short and conversational, plain spoken text, no formatting, no lists, under 60 words unless asked for more. Answer directly, most important sentence first."},
           {"role": "user", "content": "Just confirming where we are on the November 1st launch."}],
            "temperature": 0.7, "max_tokens": 200, "stream": True}
    if reasoning:
        body["reasoning_effort"] = reasoning
    t0 = time.monotonic(); first = None; first_sent = None; chunks = 0; text = ""
    try:
        with requests.post("https://api.groq.com/openai/v1/chat/completions",
                           headers={"Authorization": "Bearer " + GROQ, "Content-Type": "application/json"},
                           json=body, timeout=30, stream=True) as r:
            print("reasoning=%s status=%s" % (reasoning, r.status_code))
            if r.status_code != 200:
                print("  body:", r.text[:300]); continue
            for raw in r.iter_lines():
                if not raw:
                    continue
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
                    if first_sent is None and re.search(r"[.!?]\s", text):
                        first_sent = time.monotonic() - t0
    except Exception as e:
        print("  ERROR", type(e).__name__, str(e)[:200]); continue
    print("  chunks=%d chars=%d first_token=%.2fs first_sentence=%.2fs total=%.2fs" % (chunks, len(text), first or -1, first_sent or -1, time.monotonic()-t0))
    print("  TEXT:", repr(text))
