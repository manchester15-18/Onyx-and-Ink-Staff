import time
from pathlib import Path
from staff.discord_voice import (
    stream_groq_answer_sentences, stream_gemini_answer_sentences,
    stream_tts_pcm_chunks, _LAST_LLM_STREAM, _LAST_TTS_STREAM)

TRANSCRIPT = "Just confirming where we are on the November 1st launch."
for name, fn in [("Groq #2", stream_groq_answer_sentences), ("Gemini Lite #1", stream_gemini_answer_sentences)]:
    t0 = time.monotonic(); first = None; sentences = []
    try:
        for s in fn(Path("/app"), "Morgan", TRANSCRIPT, "James, the CEO", False):
            if first is None:
                first = time.monotonic() - t0
            sentences.append(s)
        print(name, "first_sentence=%.2fs total=%.2fs sentences=%r stats=%s" % (first or -1, time.monotonic()-t0, sentences, _LAST_LLM_STREAM))
    except Exception as e:
        print(name, "ERROR", type(e).__name__, str(e)[:200])

for sentence in ["We are on track for the November 1st launch, James."]:
    t0 = time.monotonic(); first = None; total = 0; chunks = 0
    try:
        for pcm in stream_tts_pcm_chunks(Path("/app"), "Morgan", sentence):
            if first is None:
                first = time.monotonic() - t0
            chunks += 1; total += len(pcm)
        print("TTS stream first_chunk=%.2fs total=%.2fs chunks=%d pcm_bytes=%d stats=%s" % (first or -1, time.monotonic()-t0, chunks, total, _LAST_TTS_STREAM))
    except Exception as e:
        print("TTS stream ERROR", type(e).__name__, str(e)[:200])
