import io, unittest
from staff.discord_voice import (
    _sse_events, _upsample_24k_mono_frame, decide_voice_answer, TurnTracker,
    VOICE_ROLES, VOICE_LIMITS,
)


class FakeVad:
    def __init__(self, pattern):
        self.pattern = list(pattern)
        self.i = 0

    def is_speech(self, frame, rate):
        v = self.pattern[self.i] if self.i < len(self.pattern) else False
        self.i += 1
        return v


class TestV12(unittest.TestCase):
    def test_sse_events_concatenates_and_captures_finish(self):
        body = (
            b'data: {"candidates": [{"content": {"parts": [{"text": "We are "}]}}]}\n'
            b'data: {"candidates": [{"content": {"parts": [{"text": "on track, James."}]}, "finishReason": "STOP"}]}\n'
        )
        events = list(_sse_events(io.BytesIO(body)))
        self.assertEqual("".join(t for t, _ in events), "We are on track, James.")
        self.assertEqual(events[-1][1], "STOP")

    def test_sse_events_ignores_done_and_blank(self):
        body = b'\n[data]\ndata: [DONE]\ndata: {"candidates": [{"content": {"parts": [{"text": "Hi."}]}}]}\n'
        # The [data] line is not JSON and must be skipped; [DONE] skipped.
        events = list(_sse_events(io.BytesIO(body)))
        self.assertEqual([t for t, _ in events], ["Hi."])

    def test_upsample_frame_size_and_endpoints(self):
        import struct
        pcm = struct.pack("<480h", *([0] * 240 + [1000] * 240))
        out = _upsample_24k_mono_frame(pcm)
        self.assertEqual(len(out), 3840)
        samples = struct.unpack("<1920h", out)
        self.assertEqual(samples[0], 0)
        self.assertEqual(samples[-1], 1000)
        # L and R are equal in every frame.
        self.assertTrue(all(samples[i] == samples[i + 1] for i in range(0, 1920, 2)))

    def test_turn_ends_after_25_silence_frames(self):
        tracker = TurnTracker(vad=FakeVad([True] * 3 + [False] * 40))
        frame = b"\x00" * 640
        events = []
        for _ in range(3):
            events += tracker.feed(frame)
        self.assertEqual(tracker.state, "speaking")
        ended_at = None
        for i in range(40):
            ev = tracker.feed(frame)
            if any(kind == "turn_ended" for kind, _ in ev):
                ended_at = i + 1
                break
        self.assertEqual(ended_at, 25)

    def test_decide_single_agent_always(self):
        self.assertTrue(decide_voice_answer(["Morgan"], "Morgan", "hello", None))

    def test_decide_named_agent_only(self):
        agents = ["Morgan", "Avery", "Jordan"]
        self.assertTrue(decide_voice_answer(agents, "Avery", "Avery, what do you think?", None))
        self.assertFalse(decide_voice_answer(agents, "Morgan", "Avery, what do you think?", None))

    def test_decide_everyone_all(self):
        agents = ["Morgan", "Avery"]
        self.assertTrue(decide_voice_answer(agents, "Avery", "Everyone introduce yourself", None))
        self.assertTrue(decide_voice_answer(agents, "Morgan", "Everyone introduce yourself", None))

    def test_decide_unnamed_goes_to_last_then_leader(self):
        agents = ["Morgan", "Avery"]
        self.assertTrue(decide_voice_answer(agents, "Avery", "how is it going?", "Avery"))
        self.assertFalse(decide_voice_answer(agents, "Morgan", "how is it going?", "Avery"))
        self.assertTrue(decide_voice_answer(agents, "Morgan", "how is it going?", None))
        self.assertFalse(decide_voice_answer(agents, "Avery", "how is it going?", None))


if __name__ == "__main__":
    unittest.main()


class TestVoiceRoles(unittest.TestCase):
    def test_each_agent_has_its_own_role(self):
        self.assertEqual(VOICE_ROLES["Morgan"], "Chief Operating Officer")
        self.assertEqual(VOICE_ROLES["Avery"], "Marketing Lead")
        self.assertEqual(VOICE_ROLES["Jordan"], "IT and Storefront Lead")
        self.assertEqual(VOICE_ROLES["Cameron"], "Legal and HR Lead")
        # Only Morgan is COO; a regression here is exactly how Avery
        # ended up calling himself COO in voice calls.
        self.assertEqual([a for a, r in VOICE_ROLES.items() if r == "Chief Operating Officer"], ["Morgan"])


class TestVoiceGrounding(unittest.TestCase):
    def test_voice_limits_forbid_invention_and_name_only_real_staff(self):
        self.assertIn("Never invent", VOICE_LIMITS)
        self.assertIn("no email", VOICE_LIMITS)
        for name in ("Morgan", "Avery", "Jordan", "Cameron", "James", "Jaunee"):
            self.assertIn(name, VOICE_LIMITS)
        self.assertNotIn("Maya", VOICE_LIMITS)
        self.assertNotIn("Mya", VOICE_LIMITS)
