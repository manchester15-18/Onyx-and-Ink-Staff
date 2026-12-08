import json, os, time
import requests
GROQ = os.environ.get("GROQ_API_KEY", "")
ENV_MODEL = os.environ.get("GROQ_MODEL", "")
print("env model present:", bool(ENV_MODEL))
for model in [ENV_MODEL, "llama-3.1-8b-instant", "llama-3.3-70b-versatile", "openai/gpt-oss-20b"]:
    if not model:
        continue
    body = {"model": model, "messages": [{"role": "system", "content": "You are Morgan, in a live voice call. Keep replies short, conversational, plain text, under 60 words."},
           {"role": "user", "content": "Just confirming where we are on the November 1st launch."}],
            "temperature": 0.7, "max_tokens": 200, "stream": False}
    t0 = time.monotonic()
    try:
        r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                          headers={"Authorization": "Bearer " + GROQ, "Content-Type": "application/json"},
                          json=body, timeout=30)
        print("MODEL", model, "->", r.status_code, "%.2fs" % (time.monotonic()-t0), r.text[:200])
    except Exception as e:
        print("MODEL", model, "-> ERROR", type(e).__name__, str(e)[:200])
