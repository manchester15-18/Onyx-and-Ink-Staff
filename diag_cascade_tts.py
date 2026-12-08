import time
import wave
import io
from pathlib import Path
from staff.discord_voice import _cascade_tts_wav

start = time.time()
wav = _cascade_tts_wav(Path("/app"), "Morgan", "That would be four, James.")
print("bytes", len(wav), "seconds", round(time.time() - start, 1))
print("riff", wav[:4])
with wave.open(io.BytesIO(wav)) as clip:
    print("rate", clip.getframerate(), "channels", clip.getnchannels(),
          "duration", round(clip.getnframes() / clip.getframerate(), 2))
