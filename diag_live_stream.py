import wave
import struct
import math

path = "/app/work/discord-call-audio/live-stream-morgan-1793489492.wav"
with wave.open(path, "rb") as wav:
    n = wav.getnframes()
    rate = wav.getframerate()
    frames = wav.readframes(n)
    print("frames", n, "rate", rate, "seconds", round(n / rate, 2))
samples = struct.unpack("<%dh" % (len(frames) // 2), frames)
peak = max(abs(s) for s in samples)
rms = math.sqrt(sum(s * s for s in samples) / len(samples))
print("peak", peak, "rms", round(rms, 1))
# Per-second RMS to show where speech bursts are.
for sec in range(int(n / rate) + 1):
    chunk = samples[sec * rate:(sec + 1) * rate]
    if not chunk:
        continue
    sec_rms = math.sqrt(sum(s * s for s in chunk) / len(chunk))
    loud = sum(1 for s in chunk if abs(s) > 10000) / len(chunk)
    print("sec", sec, "rms", round(sec_rms), "loud_frac", round(loud, 3))
try:
    from pathlib import Path
    from staff.voice import transcribe
    print("TRANSCRIPT:", transcribe(Path("/app"), open(path, "rb").read(), suffix=".wav"))
except Exception as error:
    print("TRANSCRIBE_ERROR:", type(error).__name__, str(error)[:300])
