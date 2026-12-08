import davey
import inspect

print("davey version:", getattr(davey, "__version__", "?"))
print("DaveSession methods:", [m for m in dir(davey.DaveSession) if not m.startswith("_")])
for name in ("decrypt_opus", "encrypt_opus", "decrypt_audio", "decrypt"):
    fn = getattr(davey.DaveSession, name, None)
    if fn:
        print(name, inspect.signature(fn))
        try:
            print(inspect.getsource(fn)[:600])
        except Exception as error:
            print("no source:", error)
