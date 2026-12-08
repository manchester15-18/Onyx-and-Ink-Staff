import re, json, base64, io, struct, zlib
import requests

# ---- Build a real 64x64 solid red PNG (no PIL needed) ----
def make_png(w, h, rgb):
    def chunk(typ, data):
        c = struct.pack(">I", len(data)) + typ + data
        c += struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)
        return c
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    raw = b""
    for _ in range(h):
        raw += b"\x00" + bytes(rgb) * w
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return base64.b64encode(sig + ihdr + idat + iend).decode()

IMG_B64 = make_png(64, 64, (255, 0, 0))
IMG_URL = f"data:image/png;base64,{IMG_B64}"

# ---- Keys from .env (never printed) ----
def read_key(name):
    with open(r'C:\OnyxAndInkStaff\.env', encoding='utf-8', errors='ignore') as f:
        for line in f:
            m = re.match(r'\s*' + name + r'\s*=\s*(.+?)\s*$', line)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    return None

GEMINI_KEY = read_key("GEMINI_API_KEY")
GROQ_KEY = read_key("GROQ_API_KEY")

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

def test_image(name, base_url, key, model):
    url = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json", **UA}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "What color is the square in this image? Answer with one word."},
            {"type": "image_url", "image_url": {"url": IMG_URL}},
        ]}],
        "max_tokens": 30,
    }
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=90)
        if r.status_code == 200:
            data = r.json()
            msg = data["choices"][0]["message"]
            content = msg.get("content")
            # image models may return image parts instead of text
            if content:
                print(f"YES  | {name} | {model} | answered: {str(content)[:60]!r}")
            else:
                print(f"YES? | {name} | {model} | 200 but no text content (keys: {list(msg.keys())})")
            return True
        else:
            err = r.text[:220].replace("\n", " ")
            print(f"NO   | {name} | {model} | HTTP {r.status_code}: {err}")
            return False
    except Exception as e:
        print(f"ERR  | {name} | {model} | {e}")
        return False

print("=== image upload test: 64x64 red square, 'What color is the square?' ===\n")

# Gemini (image-capable family)
if GEMINI_KEY:
    for m in ["gemini-2.5-flash-image", "gemini-2.5-flash", "gemini-3-pro-image", "gemini-2.0-flash"]:
        test_image("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", GEMINI_KEY, m)
else:
    print("GEMINI: no key")

print()
# Groq chat models
if GROQ_KEY:
    for m in ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "allam-2-7b"]:
        test_image("groq", "https://api.groq.com/openai/v1", GROQ_KEY, m)
else:
    print("GROQ: no key")

print()
# Pollinations (1 model)
test_image("pollinations", "https://text.pollinations.ai/openai", None, "openai-fast")

print()
# LLM7 (4 restricted models)
for m in ["codestral-latest", "minimax-m2.7", "default", "glm-5.3-flash"]:
    test_image("llm7", "https://api.llm7.io/v1", "unused", m)
