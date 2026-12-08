import json

WANT = {
    "listen_started", "live_started", "live_first_audio", "live_audio_sent",
    "live_sent", "live_input_transcript", "live_output_transcript",
    "live_interrupted", "live_closed", "live_fallback", "live_setup_failed",
    "live_attempt_no_setup", "live_go_away", "post_greeting", "packet",
    "turn_ended", "turn_saved", "transcript_source", "voice_answer_path",
    "voice_first_audio", "live_sender_failed", "live_receiver_failed",
    "live_setup_closed", "live_setup_wait_failed", "voice_crypto",
    "voice_crypto_failed", "live_stream_saved", "dave_decrypt_ok",
    "dave_decrypt_failed", "cascade_first_audio", "cascade_stream_failed",
    "cascade_stream_partial", "voice_answer_fallback", "barge_in",
    "consumer_error", "turn_ended_timeout", "raw_transcribe_failed",
    "post_text_failed",
}
lines = open("/app/work/discord-call-debug.jsonl").read().splitlines()
print("total", len(lines))
for line in lines:
    try:
        record = json.loads(line)
    except Exception:
        continue
    if record.get("time", 0) < 1793490600:
        continue
    if record.get("kind") in WANT:
        print(line)
