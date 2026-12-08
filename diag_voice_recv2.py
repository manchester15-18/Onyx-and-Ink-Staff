import os

for name in ("reader.py", "router.py", "opus.py", "sinks.py"):
    path = "/usr/local/lib/python3.13/site-packages/discord/ext/voice_recv/" + name
    text = open(path).read()
    print("=" * 20, name, len(text))
    for i, line in enumerate(text.splitlines(), 1):
        if any(k in line for k in ("def ", "class ", "decode", "decrypt", "opus", "pcm", "user_id", "ssrc")):
            print(i, line.rstrip()[:180])
