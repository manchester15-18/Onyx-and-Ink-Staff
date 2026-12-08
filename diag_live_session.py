"""One-off: prove GeminiLiveSession.start() now sees setupComplete.

Prints only model + success/failure, never the key or audio.
Run inside the dashboard container with cwd /app.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, "/app")

from staff.gemini_live import GeminiLiveSession  # noqa: E402
from staff.voice import _gemini_api_key  # noqa: E402


async def main():
    key = _gemini_api_key(Path("/app"))
    print("key present:", bool(key), flush=True)
    events = []

    def debug(kind, data=None):
        events.append(kind)
        print("debug:", kind, data, flush=True)

    session = GeminiLiveSession(
        "Morgan", "James",
        on_audio=lambda p: None,
        on_interrupted=lambda: None,
        on_turn_transcripts=lambda a, b: None,
        on_closed=lambda r: None,
        debug=debug)
    ok = await session.start(key)
    print("START OK:", ok, "MODEL:", session.model, flush=True)
    if ok:
        await session.send_text("Say hi briefly.")
        await asyncio.sleep(8)
        print("first_audio_at set:", session._first_audio_at is not None, flush=True)
    await session.close()
    print("events:", events, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
