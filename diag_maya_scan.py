import os, re
terms = [re.compile(p, re.I) for p in [r"\bMaya\b", r"\bMya\b", r"\bLeo\b", r"creative team", r"Q3 Strategy"]]
roots = ["/app/staff", "/app/work"]
for root in roots:
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.endswith((".py", ".json", ".jsonl", ".md", ".txt")):
                continue
            path = os.path.join(dirpath, fn)
            try:
                text = open(path, errors="ignore").read()
            except Exception:
                continue
            for term in terms:
                for m in term.finditer(text):
                    start = max(0, m.start() - 60)
                    print(path, ":", text[start:m.end() + 60].replace("\n", " "))
                    break
print("scan done")
