"""Tests for the Gemini Live bridge (staff/gemini_live.py).

Sync-only: protocol parsing and audio math, no websocket, no Discord.
"""

import base64
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from staff.gemini_live import (  # noqa: E402
    LivePlayback,
    build_setup_message,
    downmix_pcm48_stereo_to_16k_mono,
    parse_server_message,
    upsample_24k_mono_to_48k_stereo,
)


class TestSetupMessage(unittest.TestCase):
    def test_morgan_setup_shape(self):
        msg = build_setup_message("Morgan", "James", "gemini-3.8-live")
        setup = msg["setup"]
        self.assertEqual(setup["model"], "models/gemini-3.8-live")
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
        voice = setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
        self.assertEqual(voice, "Sulafat")
        instruction = setup["systemInstruction"]["parts"][0]["text"]
        self.assertIn("Morgan", instruction)
        self.assertIn("James", instruction)
        self.assertIn("inputAudioTranscription", setup)
        self.assertIn("outputAudioTranscription", setup)

    def test_other_agent_voice(self):
        msg = build_setup_message("Avery", "James", "gemini-3.8-live")
        voice = msg["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
        self.assertEqual(voice, "Puck")

    def test_no_transcriptions_variant(self):
        msg = build_setup_message("Morgan", "James", "gemini-3.8-live", False)
        self.assertNotIn("inputAudioTranscription", msg["setup"])


class TestParseServerMessage(unittest.TestCase):
    def test_setup_complete(self):
        self.assertEqual(parse_server_message({"setupComplete": {}}),
                         [("setup_complete", None)])

    def test_audio_part(self):
        raw = b"\x01\x02\x03\x04"
        msg = {"serverContent": {"modelTurn": {"parts": [
            {"inlineData": {"data": base64.b64encode(raw).decode()}}]}}}
        self.assertEqual(parse_server_message(msg), [("audio", raw)])

    def test_interrupted_and_turn_complete(self):
        msg = {"serverContent": {"interrupted": True, "turnComplete": True}}
        events = parse_server_message(msg)
        self.assertIn(("interrupted", None), events)
        self.assertIn(("turn_complete", None), events)

    def test_transcripts(self):
        msg = {"serverContent": {
            "inputTranscription": {"text": "what is two plus two?"},
            "outputTranscription": {"text": "Four."}}}
        events = parse_server_message(msg)
        self.assertIn(("input_transcript", "what is two plus two?"), events)
        self.assertIn(("output_transcript", "Four."), events)

    def test_unknown_ignored(self):
        self.assertEqual(parse_server_message({}), [])
        self.assertEqual(parse_server_message({"toolCall": {}}), [])
        self.assertEqual(parse_server_message("not a dict"), [])


class TestAudioMath(unittest.TestCase):
    def test_downmix_three_frames(self):
        # 3 stereo frames: (100, 200), (300, 400), (500, 600) -> 1 mono
        pcm48 = struct.pack("<hhhhhh", 100, 200, 300, 400, 500, 600)
        self.assertEqual(downmix_pcm48_stereo_to_16k_mono(pcm48),
                         struct.pack("<h", 150))

    def test_upsample_length_and_silence(self):
        pcm24 = b"\x00" * 960  # 20 ms of 24 kHz mono
        out = upsample_24k_mono_to_48k_stereo(pcm24)
        self.assertEqual(len(out), 3840)
        self.assertEqual(out, b"\x00" * 3840)

    def test_upsample_interpolation(self):
        pcm24 = struct.pack("<hh", 0, 1000)
        out = upsample_24k_mono_to_48k_stereo(pcm24)
        samples = struct.unpack("<8h", out)
        # Frames: (0,0), (500,500), (1000,1000), (1000,1000)
        self.assertEqual(samples, (0, 0, 500, 500, 1000, 1000, 1000, 1000))

    def test_playback_frame_and_clear(self):
        play = LivePlayback()
        self.assertEqual(play.read_frame(), b"\x00" * 3840)
        play.put_pcm24(b"\x00" * 960)
        self.assertEqual(play.buffered_ms(), 20)
        self.assertEqual(play.read_frame(), b"\x00" * 3840)
        self.assertEqual(play.buffered_ms(), 0)
        play.put_pcm24(struct.pack("<h", 1000) * 480)
        play.clear()
        self.assertEqual(play.buffered_ms(), 0)
        self.assertEqual(play.read_frame(), b"\x00" * 3840)


if __name__ == "__main__":
    unittest.main()
