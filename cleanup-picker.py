"""Restrict OpenWebUI picker: set explicit model_ids for Gemini (idx 2) and
Groq (idx 3) in webui.db. Everything else untouched. Prints configs
(urls + prefix + model_ids only, never keys) before and after."""
import sqlite3, json, time

db = sqlite3.connect('/app/backend/data/webui.db')

def get(k):
    row = db.execute("SELECT value FROM config WHERE key=?", (k,)).fetchone()
    return json.loads(row[0]) if row else None

def setv(k, v):
    db.execute(
        "INSERT INTO config (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (k, json.dumps(v), int(time.time())),
    )

def show(label):
    urls = get('openai.api_base_urls') or []
    cfgs = get('openai.api_configs') or {}
    print(f"--- {label} ---")
    for i, u in enumerate(urls):
        c = cfgs.get(str(i), {})
        print(f"  idx {i} | {u} | prefix={c.get('prefix_id')} | model_ids={c.get('model_ids')}")

show("BEFORE")

configs = get('openai.api_configs') or {}

# Gemini idx 2: keep only the two proven image models.
# gemini-2.5-flash is 404 on chat completions, gemini-2.0-flash is gone
# upstream, gemini-3.8-flash returns 200 with zero content (probed twice).
configs["2"]["model_ids"] = ["gemini-2.5-flash-image", "gemini-3-pro-image"]

# Groq idx 3: keep qwen vision + both gpt-oss text models.
# Dropped: allam-2-7b (403), whisper-large-v3 + turbo (audio),
# canopylabs/orpheus-* (TTS), meta-llama/llama-prompt-guard-2-* (safety),
# openai/gpt-oss-safeguard-20b (safety).
configs["3"]["model_ids"] = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]

setv('openai.api_configs', configs)
db.commit()
show("AFTER")
print("OK cleanup written")
