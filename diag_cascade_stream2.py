import time
from pathlib import Path
from staff.discord_voice import stream_gemini_answer_sentences

for transcript in (
    "Just confirming where we are on the November 1st launch.",
    "Is there anything that you need from me?",
    "where we at on the launch",
):
    start = time.time()
    sentences = []
    try:
        for sentence in stream_gemini_answer_sentences(
                Path("/app"), "Morgan", transcript, "James, the CEO", False):
            sentences.append(sentence)
            print("  SENTENCE at %.1fs:" % (time.time() - start), repr(sentence))
    except Exception as error:
        print("  STREAM_ERROR:", type(error).__name__, str(error)[:300])
    print("Q:", transcript)
    print("  TOTAL", round(time.time() - start, 1), "JOINED:", " ".join(sentences))
    print()
