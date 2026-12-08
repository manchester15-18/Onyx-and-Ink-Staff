import os
import re

roots = [
    "/usr/local/lib/python3.13/site-packages/discord/ext/voice_recv",
    "/usr/local/lib/python3.13/site-packages/discord",
]
for root in roots:
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            try:
                text = open(path, errors="ignore").read()
            except Exception:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if re.search(r"dave|e2ee|encrypt|xsalsa|nonce|secret", line, re.I):
                    print(path + ":" + str(i) + ": " + line.strip()[:200])
