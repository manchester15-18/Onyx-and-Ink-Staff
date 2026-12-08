import time
from pathlib import Path
from staff.discord_voice import stream_gemini_answer_sentences

start = time.time()
sentences = []
try:
    for sentence in stream_gemini_answer_sentences(
            Path("/app"), "Morgan", "what is two plus two?", "James, the CEO", False):
        sentences.append(sentence)
        print("SENTENCE at %.1fs:" % (time.time() - start), repr(sentence))
except Exception as error:
    print("STREAM_ERROR:", type(error).__name__, str(error)[:300])
print("TOTAL", round(time.time() - start, 1), "sentences", len(sentences))
print("JOINED:", " ".join(sentences))
