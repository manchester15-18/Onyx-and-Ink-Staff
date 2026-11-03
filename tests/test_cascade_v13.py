import unittest
from staff.discord_voice import (
    STAFF_BOT_IDS, VOICE_SPEAKERS_BY_ID, VOICE_AGENT_TURN_CAP,
    _split_discord_chunks, voice_agent_turn_allowed, _discord_post_message,
    voice_speaker_for, is_duplicate_tool_request, voice_tool_intent, is_no_speech_note,
)


class TestV13(unittest.TestCase):
    def test_staff_bot_ids_cover_all_four(self):
        self.assertEqual(set(STAFF_BOT_IDS.values()), {"Morgan", "Avery", "Jordan", "Cameron"})
        self.assertEqual(STAFF_BOT_IDS["1566084731571933294"], "Morgan")
        self.assertEqual(STAFF_BOT_IDS["1559988287333203970"], "Jordan")
        # v13.4 regression: Cameron's real bot id is ...8249673819,
        # verified via /users/@me. The transposed ...8269673819 that
        # shipped in v13 made other agents treat Cameron as an
        # unknown bot, so agent-to-agent and voice recognition broke.
        self.assertEqual(STAFF_BOT_IDS["1566084948249673819"], "Cameron")
        self.assertNotIn("1566084948269673819", STAFF_BOT_IDS)
        self.assertEqual(VOICE_SPEAKERS_BY_ID["1566084948249673819"], "Cameron, the Legal and HR Lead")

    def test_voice_speaker_for_staff_bots(self):
        self.assertEqual(voice_speaker_for("1566084814824538333"), "Avery, the Marketing Lead")
        self.assertEqual(voice_speaker_for("810500798655102976"), "James, the CEO")

    def test_split_discord_chunks(self):
        self.assertEqual(_split_discord_chunks(""), [])
        self.assertEqual(_split_discord_chunks("hi"), ["hi"])
        long_text = "x" * 4000
        chunks = _split_discord_chunks(long_text)
        self.assertTrue(all(len(c) <= 1900 for c in chunks))
        self.assertEqual("".join(chunks), long_text)
        # A slide-deck answer with a link survives chunking intact.
        answer = "I created the deck.\n\nLink: https://example.com/deck\n" + "y" * 2000
        chunks = _split_discord_chunks(answer)
        self.assertIn("https://example.com/deck", "".join(chunks))

    def test_agent_turn_cap_boundaries(self):
        self.assertTrue(voice_agent_turn_allowed(0))
        self.assertTrue(voice_agent_turn_allowed(VOICE_AGENT_TURN_CAP - 1))
        self.assertFalse(voice_agent_turn_allowed(VOICE_AGENT_TURN_CAP))
        self.assertFalse(voice_agent_turn_allowed(VOICE_AGENT_TURN_CAP + 5))

    def test_discord_post_message_no_token_never_calls_network(self):
        self.assertFalse(_discord_post_message("", "1559991379428515943", "hi"))
        self.assertFalse(_discord_post_message("token", "", "hi"))


if __name__ == "__main__":
    unittest.main()


class TestV131(unittest.TestCase):
    def test_duplicate_tool_request(self):
        running = ["Create a slideshow about the launch"]
        self.assertTrue(is_duplicate_tool_request("create a slideshow about the launch", running))
        self.assertTrue(is_duplicate_tool_request("Create a slideshow about the launch!", running))
        self.assertFalse(is_duplicate_tool_request("Send an email to James", running))
        self.assertFalse(is_duplicate_tool_request("", running))
        self.assertFalse(is_duplicate_tool_request("create a slideshow about the launch", []))

    def test_duplicate_tool_request_prefix(self):
        running = ["Create a slideshow about the November 1 launch and pricing"]
        self.assertTrue(is_duplicate_tool_request("Create a slideshow about the November 1 launch", running))


class TestV133(unittest.TestCase):
    def test_voice_tool_intent_design_requests(self):
        self.assertTrue(voice_tool_intent("Get me five Christmas tumbler designs"))
        self.assertTrue(voice_tool_intent("Make a mockup for the new tumbler"))
        self.assertFalse(voice_tool_intent("What is two plus two?"))
        self.assertFalse(voice_tool_intent("Tell me about the launch"))

    def test_no_speech_note_detection(self):
        self.assertTrue(is_no_speech_note("I couldn't quite make that out, James. Say it again."))
        self.assertTrue(is_no_speech_note("I could not make out that last bit."))
        self.assertFalse(is_no_speech_note("Hello James, how are you?"))
