"""One probe: full gemini-3.8-flash chat response, to see whether the 200
carries usable content anywhere (content / reasoning_content / parts)."""
import re, json
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

def read_key(name):
    with open(r'C:\OnyxAndInkStaff\.env', encoding='utf-8', errors='ignore') as f:
        for line in f:
            m = re.match(r'\s*' + name + r'\s*=\s*(.+?)\s*$', line)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    return None

key = read_key("GEMINI_API_KEY")
r = requests.post(
    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}", **UA},
    json={"model": "gemini-3.8-flash",
          "messages": [{"role": "user", "content": "Reply with exactly the word OK."}],
          "max_tokens": 50},
    timeout=60)
print("status:", r.status_code)
print(json.dumps(r.json(), indent=1)[:2000])
