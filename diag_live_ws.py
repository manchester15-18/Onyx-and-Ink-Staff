"""One-off Live WebSocket diagnostic: why did setupComplete never arrive?

Prints only message kinds, close codes/reasons and error fields.
Never prints the API key, the setup payload, or audio data.
Run inside the dashboard container with cwd /app.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, "/app")

from staff.gemini_live import build_setup_message  # noqa: E402
from staff.voice import _gemini_api_key  # noqa: E402


async def try_model(key, model):
    import aiohttp

    url = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        "?key=" + key
    )
    print("MODEL", model, flush=True)
    try:
        session = aiohttp.ClientSession()
        ws = await session.ws_connect(url, heartbeat=30,
                                      timeout=aiohttp.ClientTimeout(total=30))
        print("  connected, sending setup", flush=True)
        await ws.send_json(build_setup_message("Morgan", "James", model))
        for _ in range(10):
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=15)
            except asyncio.TimeoutError:
                print("  timeout waiting for a message", flush=True)
                break
            print("  msg type:", msg.type, "data:", str(msg.data)[:300],
                  "extra:", str(getattr(msg, "extra", None))[:200], flush=True)
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    parsed = json.loads(msg.data)
                except Exception:
                    continue
                if "setupComplete" in parsed:
                    print("  SETUP COMPLETE", flush=True)
                    await ws.close()
                    await session.close()
                    return True
                if "error" in parsed:
                    print("  server error field present", flush=True)
            elif msg.type in (aiohttp.WSMsgType.CLOSE,
                              aiohttp.WSMsgType.CLOSED,
                              aiohttp.WSMsgType.ERROR):
                break
        await ws.close()
        await session.close()
        return False
    except Exception as error:
        print("  exception:", type(error).__name__, str(error)[:300], flush=True)
        return False


async def main():
    key = _gemini_api_key(Path("/app"))
    print("key present:", bool(key), "key len:", len(key) if key else 0, flush=True)
    if not key:
        return
    for model in ("gemini-3.8-live", "gemini-2.5-flash-native-audio-latest"):
        if await try_model(key, model):
            print("SUCCESS", model, flush=True)
            return
    print("ALL MODELS FAILED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
