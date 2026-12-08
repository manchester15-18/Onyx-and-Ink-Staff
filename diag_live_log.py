import json

WANT = {
    "listen_started", "live_started", "live_first_audio", "live_audio_sent",
    "live_sent", "live_input_transcript", "live_output_transcript",
    "live_interrupted", "live_closed", "live_fallback", "live_setup_failed",
    "live_attempt_no_setup", "live_go_away", "post_greeting", "packet",
    "turn_ended", "turn_saved", "transcript_source", "voice_answer_path",
    "voice_first_audio", "live_sender_failed", "live_receiver_failed",
    "live_setup_closed", "live_setup_wait_failed",
}
lines = open("/app/work/discord-call-debug.jsonl").read().splitlines()
print("total", len(lines))
for line in lines[-400:]:
    try:
        record = json.loads(line)
    except Exception:
        continue
    if record.get("kind") in WANT:
        print(line)
