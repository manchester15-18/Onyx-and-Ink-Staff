"""Inspect OpenWebUI picker state: live Groq/Gemini model lists, plain-text test
of gemini-3.8-flash, and current openai.api_configs from webui.db.
Keys are read from C:\\OnyxAndInkStaff\\.env and NEVER printed."""
import re, json, subprocess, sys
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

def read_key(name):
    with open(r'C:\OnyxAndInkStaff\.env', encoding='utf-8', errors='ignore') as f:
        for line in f:
            m = re.match(r'\s*' + name + r'\s*=\s*(.+?)\s*$', line)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    return None

GEMINI_KEY = read_key("GEMINI_API_KEY")
GROQ_KEY = read_key("GROQ_API_KEY")
print("keys present:", "GEMINI" if GEMINI_KEY else "NO GEMINI", "|", "GROQ" if GROQ_KEY else "NO GROQ")

# --- current api_configs (urls + prefix + model_ids only, never keys) ---
dump_py = (
    "import sqlite3, json; "
    "db = sqlite3.connect('/app/backend/data/webui.db'); "
    "urls = json.loads(db.execute(\"SELECT value FROM config WHERE key='openai.api_base_urls'\").fetchone()[0]); "
    "cfgs = json.loads(db.execute(\"SELECT value FROM config WHERE key='openai.api_configs'\").fetchone()[0]); "
    "print(json.dumps([{'idx': i, 'url': u, 'prefix': cfgs.get(str(i), {}).get('prefix_id'), 'model_ids': cfgs.get(str(i), {}).get('model_ids'), 'enable': cfgs.get(str(i), {}).get('enable')} for i, u in enumerate(urls)], indent=1))"
)
p = subprocess.run(['docker', 'exec', 'open-webui', 'python3', '-c', dump_py],
                   capture_output=True, text=True)
print("--- current api_configs ---")
print(p.stdout.strip() or "(empty)")
if p.stderr.strip():
    print("STDERR:", p.stderr.strip()[:500])

# --- live Groq model list ---
if GROQ_KEY:
    try:
        r = requests.get("https://api.groq.com/openai/v1/models",
                         headers={"Authorization": f"Bearer {GROQ_KEY}", **UA}, timeout=30)
        print("--- groq /models:", r.status_code, "---")
        if r.status_code == 200:
            for m in sorted(x["id"] for x in r.json().get("data", [])):
                print("  GROQ:", m)
        else:
            print("  error:", r.text[:300])
    except Exception as e:
        print("  GROQ list ERR:", e)

# --- live Gemini model list (OpenAI-compat endpoint) ---
if GEMINI_KEY:
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/openai/models",
                         headers={"Authorization": f"Bearer {GEMINI_KEY}", **UA}, timeout=30)
        print("--- gemini /models:", r.status_code, "---")
        if r.status_code == 200:
            ids = sorted(x["id"] for x in r.json().get("data", []))
            print("  count:", len(ids))
            for m in ids:
                print("  GEMINI:", m)
        else:
            print("  error:", r.text[:300])
    except Exception as e:
        print("  GEMINI list ERR:", e)

# --- plain-text test of gemini-3.8-flash ---
if GEMINI_KEY:
    try:
        r = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {GEMINI_KEY}", **UA},
            json={"model": "gemini-3.8-flash",
                  "messages": [{"role": "user", "content": "Reply with exactly the word OK."}],
                  "max_tokens": 20},
            timeout=60)
        print("--- gemini-3.8-flash plain text:", r.status_code, "---")
        if r.status_code == 200:
            print("  answer:", repr(r.json()["choices"][0]["message"].get("content")))
        else:
            print("  error:", r.text[:300])
    except Exception as e:
        print("  3.8-flash test ERR:", e)
