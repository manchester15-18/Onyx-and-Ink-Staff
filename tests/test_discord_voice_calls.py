"""Discord voice calls, voice-message replies, and multi-bot gateways.

Offline tests: the Discord API is stubbed, the voice engine is
stubbed, and no token values leave the test. Covers the Oct 31, 2026
build: TurnTracker endpointing and barge-in, the 48k stereo to 16k
mono downmix, voice-message attachments transcribed and answered by
voice, scoped per-agent gateways with ownership dedup, dynamic spawn
when a token appears, and /join-voice + /leave-voice interactions.
"""
import asyncio
import json
import re
import struct
import sys
import tempfile
import time
import unittest
import wave
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from staff.discord_bridge import DiscordBridge, DISCORD_COMMANDS
from staff.discord_voice import (
    TurnTracker, VoiceSession, downmix_pcm48_stereo_to_16k_mono, pcm_to_wav,
    resample_pcm48_to_16k_wav, slice_raw_for_turn, voice_speaker_for)

STAFF_CHANNEL = '111111111111111111'
AVERY_CHANNEL = '222222222222222222'
VOICE_CHANNEL = '333333333333333333'
SHARED_TOKEN = 'shared-token'
AVERY_TOKEN = 'avery-token'
FULL = 'Hey Jauneé, good to meet you. I am Avery, the marketing lead, and I am glad you are here.'


class FakeChat:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def ask(self, agent, body, request_id, source='discord', attachments=None, no_tools=False, speaker=''):
        self.calls.append({'agent': agent, 'body': body, 'request_id': request_id,
                           'source': source, 'attachments': attachments, 'no_tools': no_tools, 'speaker': speaker})
        return self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]


class CapturingBridge(DiscordBridge):
    def __init__(self, root, chat, scope=''):
        super().__init__(root, chat, None, scope=scope)
        self.calls = []

    def api(self, method, path, token, **kwargs):
        self.calls.append({'method': method, 'path': path, 'token': token,
                           'json': kwargs.get('json'), 'files': bool(kwargs.get('files'))})
        if path == '/applications/@me':
            return {'id': '999'}
        return {}


def _root_with_env(tmp, avery_token=True, morgan_token=False):
    root = Path(tmp)
    (root / 'work').mkdir(parents=True)
    env = ('DISCORD_ENABLED=true\nDISCORD_BOT_TOKEN=%s\n'
           'DISCORD_STAFF_CHANNEL_ID=%s\nDISCORD_AVERY_CHANNEL_ID=%s\n'
           % (SHARED_TOKEN, STAFF_CHANNEL, AVERY_CHANNEL))
    if avery_token:
        env += 'DISCORD_AVERY_BOT_TOKEN=%s\n' % AVERY_TOKEN
    if morgan_token:
        env += 'DISCORD_MORGAN_BOT_TOKEN=dummy-morgan-token\n'
    (root / '.env').write_text(env)
    return root


def _message(channel, text, attachments=None, guild_id='777'):
    data = {'id': '555', 'author': {'id': '123', 'bot': False},
            'channel_id': channel, 'content': text, 'attachments': attachments or []}
    if guild_id:
        data['guild_id'] = guild_id
    return data


def _speak_stub(root, agent, text):
    return {'data': b'OggS-fake', 'format': 'OGG', 'duration_seconds': 3.0,
            'provider': 'Gemini text-to-speech'}


class FakeResponse:
    def __init__(self, content):
        self.content = content
        self.status_code = 200
        self.ok = True


class ScriptedVAD:
    """VAD that returns a scripted speech/silence pattern per frame."""

    def __init__(self, pattern):
        self.pattern = list(pattern)
        self.index = 0

    def is_speech(self, frame, rate):
        value = self.pattern[min(self.index, len(self.pattern) - 1)]
        self.index += 1
        return value


def _silence_frames(n):
    return b'\x00' * (640 * n)


class TurnTrackerTests(unittest.TestCase):
    def test_turn_ends_after_silence_and_keeps_pre_roll(self):
        tracker = TurnTracker(vad=ScriptedVAD([False] * 5 + [True] * 3 + [False] * 40))
        events = tracker.feed(_silence_frames(5) + b'\x01' * (640 * 3) + _silence_frames(40))
        ended = [p for e, p in events if e == 'turn_ended']
        self.assertEqual(len(ended), 1)
        pcm, truncated = ended[0]
        self.assertFalse(truncated)
        # 5 pre-roll silence frames + 3 speech frames; trailing silence trimmed.
        self.assertEqual(len(pcm), 640 * 8)

    def test_barge_in_fires_after_debounce_not_grace(self):
        tracker = TurnTracker(vad=ScriptedVAD([True] * 16 + [False] * 40))
        tracker.set_playing(True, now=0.0)
        events = tracker.feed(b'\x01' * (640 * 10), now=0.1)
        self.assertEqual([e for e, _ in events], [])
        events = tracker.feed(b'\x01' * (640 * 6), now=10.0)
        self.assertEqual([e for e, _ in events], ['barge_in'])
        events = tracker.feed(_silence_frames(40), now=10.0)
        ended = [p for e, p in events if e == 'turn_ended']
        self.assertEqual(len(ended), 1)
        # Barge turns start at the barge run, never from playback-era pre-roll.
        self.assertEqual(len(ended[0][0]), 640 * 6)

    def test_long_turn_is_truncated_at_sixty_seconds(self):
        tracker = TurnTracker(vad=ScriptedVAD([True] * 100), max_seconds=1)
        events = tracker.feed(b'\x01' * (640 * 60))
        ended = [p for e, p in events if e == 'turn_ended']
        self.assertEqual(len(ended), 1)
        self.assertTrue(ended[0][1])


class AudioHelperTests(unittest.TestCase):
    def test_downmix_averages_channels_and_decimates(self):
        frames = [(3000, 1000)] * 6
        pcm48 = b''.join(struct.pack('<hh', left, right) for left, right in frames)
        out = downmix_pcm48_stereo_to_16k_mono(pcm48)
        self.assertEqual(struct.unpack('<hh', out), (2000, 2000))

    def test_pcm_to_wav_header(self):
        wav_bytes = pcm_to_wav(b'\x00\x00' * 16000)
        with wave.open(BytesIO(wav_bytes), 'rb') as wav:
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertEqual(wav.getnframes(), 16000)

    def test_resample_raw48_to_16k_wav(self):
        import math, struct, wave, io
        samples = []
        for i in range(48000):
            v = int(12000 * math.sin(2 * math.pi * 440 * i / 48000))
            samples += [v, v]
        raw = struct.pack('<%dh' % len(samples), *samples)
        wav_bytes = resample_pcm48_to_16k_wav(raw)
        self.assertIsNotNone(wav_bytes)
        with wave.open(io.BytesIO(wav_bytes), 'rb') as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getnframes(), 16000)

    def test_slice_raw_for_turn_matches_turn_length(self):
        raw = bytes(range(256)) * 100
        turn_len = 640
        sliced = slice_raw_for_turn(raw, turn_len)
        self.assertEqual(len(sliced), turn_len * 6)
        self.assertEqual(sliced, raw[-turn_len * 6:])
        self.assertIsNone(slice_raw_for_turn(b'\x00' * 100, turn_len))


class VoiceMessageTests(unittest.TestCase):
    def _voice_message(self):
        return _message(AVERY_CHANNEL, '', attachments=[
            {'filename': 'voice-message.ogg', 'size': 1234,
             'url': 'https://cdn.discordapp.com/voice.ogg'}])

    def test_voice_message_is_transcribed_and_answered_by_voice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat([FULL])
            bridge = CapturingBridge(root, chat)
            with patch('staff.discord_bridge.requests.get', return_value=FakeResponse(b'OggS-fake')), \
                    patch('staff.voice.transcribe', return_value='Hello from voice'), \
                    patch('staff.voice.speak', side_effect=_speak_stub), \
                    patch.object(DiscordBridge, 'ogg_to_mp3', return_value=b'ID3fake'):
                bridge.handle_message(self._voice_message(), SHARED_TOKEN)
        self.assertEqual(len(chat.calls), 1)
        self.assertIn('Voice message transcribed: "Hello from voice"', chat.calls[0]['body'])
        self.assertEqual(chat.calls[0]['attachments'], [])
        self.assertTrue(chat.calls[0]['no_tools'])
        self.assertEqual(len([c for c in bridge.calls if c['files']]), 1)

    def test_transcription_failure_sends_a_note_not_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat([FULL])
            bridge = CapturingBridge(root, chat)
            with patch('staff.discord_bridge.requests.get', return_value=FakeResponse(b'OggS-fake')), \
                    patch('staff.voice.transcribe', side_effect=RuntimeError('whisper down')):
                bridge.handle_message(self._voice_message(), SHARED_TOKEN)
        self.assertEqual(chat.calls, [])
        notes = [c for c in bridge.calls if c['json'] and 'could not transcribe' in str(c['json'].get('content', ''))]
        self.assertEqual(len(notes), 1)


class MultiBotTests(unittest.TestCase):
    def test_ownership_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, morgan_token=True)
            shared = CapturingBridge(root, FakeChat([]))
            morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
            avery = CapturingBridge(root, FakeChat([]), scope='Avery')
            avery_channel = _message(AVERY_CHANNEL, 'Hi')
            staff_floor = _message(STAFF_CHANNEL, 'Hi')
            self.assertFalse(shared.owns_message(avery_channel))
            self.assertTrue(avery.owns_message(avery_channel))
            self.assertFalse(shared.owns_message(staff_floor))
            self.assertTrue(morgan.owns_message(staff_floor))
            self.assertFalse(avery.owns_message(staff_floor))
            dm = _message(AVERY_CHANNEL, 'Hi', guild_id=None)
            self.assertTrue(shared.owns_message(dm))
            self.assertTrue(avery.owns_message(dm))

    def test_morgan_falls_back_to_agent_channel_without_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, avery_token=False, morgan_token=True)
            shared = CapturingBridge(root, FakeChat([]))
            morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
            self.assertTrue(morgan.owns_message(_message(AVERY_CHANNEL, 'Hi')))
            self.assertFalse(shared.owns_message(_message(AVERY_CHANNEL, 'Hi')))

    def test_staff_floor_topic_message_owned_by_topic_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, morgan_token=True)
            morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
            avery = CapturingBridge(root, FakeChat([]), scope='Avery')
            msg = _message(STAFF_CHANNEL, 'Make a tumbler wrap mockup')
            self.assertTrue(avery.owns_message(msg))
            self.assertFalse(morgan.owns_message(msg))

    def test_staff_floor_fanout_owned_by_morgan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, morgan_token=True)
            morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
            avery = CapturingBridge(root, FakeChat([]), scope='Avery')
            msg = _message(STAFF_CHANNEL, 'Hey everyone, introduce yourselves')
            self.assertTrue(morgan.owns_message(msg))
            self.assertFalse(avery.owns_message(msg))

    def test_staff_floor_falls_back_to_morgan_without_topic_agent_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, morgan_token=True)
            morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
            # Cameron has no token in the test env, so Morgan owns
            # Cameron-topic staff-floor messages as a fallback.
            self.assertTrue(morgan.owns_message(_message(STAFF_CHANNEL, 'Refund policy done?')))

    def test_scoped_bridge_defaults_routing_to_itself(self):
        # Separate roots: the follower file is per-root, and sharing one
        # root across bridges would leak the first bridge's last agent
        # into the second bridge's routing, which is not how live
        # ownership works (run() gates handle_message by owns_message).
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat(['Hello back.'])
            bridge = CapturingBridge(root, chat, scope='Avery')
            bridge.handle_message(_message(STAFF_CHANNEL, 'Hello everyone'), SHARED_TOKEN)
            self.assertEqual(chat.calls[0]['agent'], 'Avery')
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            shared_chat = FakeChat(['Hello back.'])
            shared = CapturingBridge(root, shared_chat)
            shared.handle_message(_message(STAFF_CHANNEL, 'Hello everyone'), SHARED_TOKEN)
            self.assertEqual(shared_chat.calls[0]['agent'], 'Morgan')

    def test_spawn_starts_one_thread_per_configured_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            shared = CapturingBridge(root, FakeChat([]))
            started = []

            class FakeThread:
                def __init__(self, target=None, daemon=None):
                    self.target = target

                def start(self):
                    started.append(self.target)

            shared._spawn_missing_agent_bridges(thread_factory=FakeThread)
            self.assertEqual(list(shared._agent_bridges), ['Avery'])
            self.assertEqual(len(started), 1)
            shared._spawn_missing_agent_bridges(thread_factory=FakeThread)
            self.assertEqual(len(started), 1)


class VoiceCallCommandTests(unittest.TestCase):
    def _interaction(self, name, options):
        return {'type': 2, 'id': '111', 'token': 'itoken', 'channel_id': STAFF_CHANNEL,
                'guild_id': '777777777777777777', 'member': {'user': {'id': '123', 'bot': False}},
                'data': {'name': name, 'options': options}}

    def test_join_and_leave_voice_route_to_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat([]))

            class FakeSupervisor:
                def __init__(self):
                    self.joins = []
                    self.leaves = []

                def request_join(self, agent, guild, channel, text_channel=None):
                    self.joins.append((agent, guild, channel, text_channel))

                def request_leave(self, agent):
                    self.leaves.append(agent)

            supervisor = FakeSupervisor()
            bridge.voice_supervisor = lambda: supervisor
            bridge.handle_interaction(self._interaction('join-voice', [
                {'name': 'agent', 'value': 'Avery'},
                {'name': 'channel', 'value': VOICE_CHANNEL}]), SHARED_TOKEN)
            self.assertEqual(supervisor.joins, [('Avery', '777777777777777777', VOICE_CHANNEL, STAFF_CHANNEL)])
            followups = [c for c in bridge.calls if c['path'].startswith('/webhooks/999/')]
            self.assertIn('Joining Avery', followups[-1]['json']['content'])
            bridge.handle_interaction(self._interaction('leave-voice', [
                {'name': 'agent', 'value': 'Avery'}]), SHARED_TOKEN)
            self.assertEqual(supervisor.leaves, ['Avery'])

    def test_join_voice_without_token_is_refused_before_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp, avery_token=False)
            bridge = CapturingBridge(root, FakeChat([]))

            class FakeSupervisor:
                def __init__(self):
                    self.joins = []

                def request_join(self, *args, **kwargs):
                    self.joins.append(args)

            supervisor = FakeSupervisor()
            bridge.voice_supervisor = lambda: supervisor
            bridge.handle_interaction(self._interaction('join-voice', [
                {'name': 'agent', 'value': 'Avery'},
                {'name': 'channel', 'value': VOICE_CHANNEL}]), SHARED_TOKEN)
            self.assertEqual(supervisor.joins, [])
            followups = [c for c in bridge.calls if c['path'].startswith('/webhooks/999/')]
            self.assertIn('does not have their own Discord bot token', followups[-1]['json']['content'])

    def test_call_commands_are_registered_with_agent_choices(self):
        names = [c['name'] for c in DISCORD_COMMANDS]
        self.assertIn('join-voice', names)
        self.assertIn('leave-voice', names)
        join = [c for c in DISCORD_COMMANDS if c['name'] == 'join-voice'][0]
        agent_option = [o for o in join['options'] if o['name'] == 'agent'][0]
        self.assertEqual([c['value'] for c in agent_option['choices']],
                         ['Morgan', 'Avery', 'Jordan', 'Cameron'])
        channel_option = [o for o in join['options'] if o['name'] == 'channel'][0]
        self.assertEqual(channel_option['type'], 7)
        self.assertEqual(channel_option['channel_types'], [2])


class InteractionRequestIdTests(unittest.TestCase):
    """Slash-command turns must pass agent_chat.ask's request_id check:
    a UUID or 'discord:<digits>'. The old 'discord:interaction:<id>'
    format failed validation, so every slash chat command errored."""

    def test_interaction_request_id_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat(['hello'])
            bridge = CapturingBridge(root, chat)
            interaction = {'type': 2, 'id': '111', 'token': 'itoken',
                           'channel_id': STAFF_CHANNEL,
                           'guild_id': '777777777777777777',
                           'member': {'user': {'id': '123', 'bot': False}},
                           'data': {'name': 'morgan',
                                    'options': [{'name': 'message', 'value': 'hi'}]}}
            bridge.handle_interaction(interaction, SHARED_TOKEN)
            self.assertEqual(chat.calls[0]['request_id'], 'discord:111')
            self.assertIsNotNone(re.fullmatch(
                r'(?:[a-f0-9-]{36}|discord:\d+)', chat.calls[0]['request_id']))


class VoiceSessionStartTests(unittest.TestCase):
    """VoiceSession.start() must reach channel.connect() even though
    discord.py Client.start() blocks until the client closes. The old
    code awaited start() inline, so connect() never ran and agents
    never joined a voice channel (with no error anywhere)."""

    def test_start_connects_even_when_client_start_blocks(self):
        import discord

        class FakeVC:
            def __init__(self):
                self.listened = False

            def listen(self, sink):
                self.listened = True

            def is_playing(self):
                return False

            def stop_playing(self):
                pass

            def stop_listening(self):
                pass

            async def disconnect(self):
                pass

        class FakeChannel:
            def __init__(self):
                self.connected_cls = None
                self.vc = FakeVC()

            async def connect(self, cls=None):
                self.connected_cls = cls
                return self.vc

        class FakeClient:
            def __init__(self, intents=None):
                self.started = False
                self.closed = False
                self.channel = FakeChannel()

            def add_listener(self, *args):
                pass

            async def login(self, token):
                self.started = True

            async def connect(self):
                await asyncio.Event().wait()

            async def wait_until_ready(self):
                await asyncio.sleep(0)

            def get_channel(self, channel_id):
                return self.channel

            async def fetch_channel(self, channel_id):
                return self.channel

            async def close(self):
                self.closed = True

        class FakeSupervisor:
            def __init__(self, tmp):
                self.root = Path(tmp)
                self.chat = FakeChat([])
                self.loop = asyncio.new_event_loop()
                self.sessions = {}

            def token(self, agent):
                return 'tok'

        async def run_case(tmp):
            supervisor = FakeSupervisor(tmp)
            session = VoiceSession(supervisor, 'Avery', '777', VOICE_CHANNEL, STAFF_CHANNEL)
            with patch('discord.Client', FakeClient), \
                    patch('discord.opus.is_loaded', return_value=True):
                await asyncio.wait_for(session.start(), timeout=5)
                await asyncio.sleep(0)
                self.assertTrue(session.client.started)
                self.assertIs(session.vc, session.client.channel.vc)
                self.assertTrue(session.vc.listened)
                self.assertEqual(session.client.channel.connected_cls.__name__,
                                 'VoiceRecvClient')
                await session.leave()
                self.assertTrue(session.client.closed)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run_case(tmp))


class ConversationFollowerTests(unittest.TestCase):
    """Topic routing + last-agent memory for shared channels."""

    def _bridge(self, tmp):
        root = _root_with_env(tmp)
        return CapturingBridge(root, FakeChat([])), root

    def test_refund_policy_routes_to_cameron(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, body = bridge.route_agent('Refund policy done?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            self.assertEqual(body, 'Refund policy done?')

    def test_site_routes_to_jordan_and_design_to_avery(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, _body = bridge.route_agent('Can you check the site?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Jordan')
            agent, _body = bridge.route_agent('Make a tumbler wrap mockup', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Avery')

    def test_tie_falls_back_to_default(self):
        # "site launch" hits Jordan (site) and Morgan (launch) equally.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, _body = bridge.route_agent('How is the site launch going?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Morgan')

    def test_name_prefix_beats_topic_and_channel_beats_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, body = bridge.route_agent('Morgan: refund policy?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual((agent, body), ('Morgan', 'refund policy?'))
            agent, _body = bridge.route_agent('refund policy?', AVERY_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Avery')

    def test_word_boundaries_do_not_false_positive(self):
        # "artwork" must not trip Morgan's "work"; it is Avery's via artwork.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, _body = bridge.route_agent('Check the artwork', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Avery')

    def test_follower_beats_topic(self):
        # v13.5 audit: Cameron answered, then a follow-up mentioning
        # "preview" (a Jordan keyword) went to Jordan, who had no
        # context. Follower now beats topic; topic only fires with
        # no fresh follower.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, _body = bridge.route_agent('Refund policy done?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            agent, _body = bridge.route_agent('And the shipping?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            agent, _body = bridge.route_agent('So I visited the link you provided and it just takes me to the preview homepage', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            agent, _body = bridge.route_agent('Thanks', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')

    def test_fresh_topic_still_switches_agent(self):
        # v13.5: follower beats topic ONLY for a genuine follow-up.
        # A fresh topic request, with no follow-up marker, still
        # switches to the topic agent.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, _body = bridge.route_agent('Refund policy done?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            agent, _body = bridge.route_agent('How is the site?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Jordan')
            agent, _body = bridge.route_agent('Thanks', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Jordan')

    def test_policy_and_link_questions_need_tools(self):
        # v13.6 phantom-work fix: policy / live / link questions
        # must go through the tool loop, not the fast LLM-only path.
        from staff.agent_chat import AgentChat
        self.assertTrue(AgentChat.needs_tools('Just getting those policies to me'))
        self.assertTrue(AgentChat.needs_tools('Refund policy done?'))
        self.assertTrue(AgentChat.needs_tools('So I visited the link you provided and it just takes me to the preview homepage'))
        self.assertFalse(AgentChat.needs_tools('Thanks'))

    def test_storefront_policy_link_returning_homepage_is_flagged(self):
        # v13.6: /legal returning the homepage title is a fallback,
        # not the page claimed. A real policy page, a non-policy
        # link, and a fetch error are not flagged.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            class Resp:
                def __init__(self, status, text):
                    self.status_code = status
                    self.text = text
            def fetcher(url):
                if 'legal' in url:
                    return Resp(200, '<title>Onyx & Ink | Gifts, Made Personal</title> homepage hero')
                if 'privacy' in url:
                    return Resp(200, '<h1>Privacy Policy</h1> policy text')
                raise RuntimeError('dns down')
            failed = bridge._check_storefront_links(
                'See https://preview.onyx-and-ink-site.pages.dev/legal and '
                'https://preview.onyx-and-ink-site.pages.dev/privacy and '
                'https://example.com/legal and '
                'https://preview.onyx-and-ink-site.pages.dev/refund',
                fetcher=fetcher)
            self.assertIn('https://preview.onyx-and-ink-site.pages.dev/legal', failed)
            self.assertNotIn('https://preview.onyx-and-ink-site.pages.dev/privacy', failed)
            self.assertNotIn('https://example.com/legal', failed)
            # refund fetch error = unknown, not failed
            self.assertNotIn('https://preview.onyx-and-ink-site.pages.dev/refund', failed)

    def test_tool_json_is_normalized_and_never_posted_raw(self):
        # v13.7: Morgan posted {"tool": "project_context", ...}
        # verbatim in #morgan instead of answering.
        from staff.agent_chat import AgentChat
        cmd = AgentChat.normalize_tool_command({'tool': 'project_context', 'project_name': 'Nov 1 Site Launch', 'aspect': 'full'})
        self.assertEqual(cmd, {'action': 'project_context', 'arguments': {'project_name': 'Nov 1 Site Launch', 'aspect': 'full'}})
        self.assertEqual(AgentChat.normalize_tool_command({'action': 'project_context', 'arguments': {}}), {'action': 'project_context', 'arguments': {}})
        self.assertTrue(AgentChat.needs_tools('Morgan has everyone completed what they need for the site launch tomorrow'))
        self.assertTrue(AgentChat.needs_tools('Tell me about the project'))
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            self.assertEqual(bridge._sanitize_posted_answer('{"tool": "project_context", "project_name": "Nov 1 Site Launch", "aspect": "full"}'),
                             'Sorry, that answer came back in the wrong format (a tool call instead of a reply), so I am not posting it as-is. Please ask again and I will answer in plain text.')
            self.assertEqual(bridge._sanitize_posted_answer('{"answer": "On track for launch."}'), 'On track for launch.')
            self.assertEqual(bridge._sanitize_posted_answer('On track for launch.'), 'On track for launch.')

    def test_filler_named_agent_routes_to_that_agent(self):
        # "Also Cameron, ..." was not treated as named before v13.5.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            agent, body = bridge.route_agent('Also Cameron, I need those policies to make sure they align correctly', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')
            self.assertEqual(body, 'I need those policies to make sure they align correctly')
            agent, _body = bridge.route_agent('So I visited the link', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Cameron')

    def test_follower_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, root = self._bridge(tmp)
            bridge.route_agent('Refund policy done?', STAFF_CHANNEL, user_id='u1')
            follower = Path(root) / 'work' / 'discord-follower.json'
            data = json.loads(follower.read_text())
            for entry in data.values():
                entry['ts'] = time.time() - 4000
            follower.write_text(json.dumps(data))
            agent, _body = bridge.route_agent('Thanks', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Morgan')
            agent, _body = bridge.route_agent('How is the site?', STAFF_CHANNEL, user_id='u1')
            self.assertEqual(agent, 'Jordan')

    def test_voice_command_routes_by_its_message_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Refund policy is ready.']))
            data = {
                'type': 2, 'id': '777', 'token': 'tok',
                'data': {'name': 'voice', 'options': [{'name': 'message', 'value': 'Refund policy done?'}]},
                'channel_id': STAFF_CHANNEL,
                'member': {'user': {'id': 'u1'}},
            }
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(data, SHARED_TOKEN)
            self.assertEqual(bridge.chat.calls[0]['agent'], 'Cameron')


    def test_agent_request_only_blocks_acknowledgement_loop(self):
        # v13.8: Morgan <-> Cameron "Thanks / Appreciate it /
        # Will do / You're welcome / Talk soon" ping-ponged to
        # the cap, with every turn forwarded so each message
        # appeared twice. Acknowledgements are not requests.
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _root = self._bridge(tmp)
            for msg in [
                '**Cameron → Morgan**\nThe shared doc is ready with all four policies for James and Jaunee to review.',
                '**Morgan → Cameron**\nThanks, Cameron — I will make sure James and Jaunee get eyes on it today.',
                '**Cameron → Morgan**\nAppreciate it, Morgan. Let me know if anything comes up.',
                '**Morgan → Cameron**\nWill do. Thanks for getting those polished.',
                '**Cameron → Morgan**\nYou are welcome. Good luck with the launch.',
                '**Morgan → Cameron**\nThanks, Cameron. Talk soon.',
            ]:
                self.assertFalse(bridge._is_agent_request(msg), msg)
            for msg in [
                '**Morgan → Cameron**\nJames needs the site policies finalized before tomorrow launch. Please confirm when they are ready.',
                '**Cameron → Morgan**\nShared doc ready — do you want me to email it to James?',
                '**Morgan → Cameron**\nWe need the Privacy Policy finished.',
                '**Cameron → Morgan**\nCan you check this draft?',
            ]:
                self.assertTrue(bridge._is_agent_request(msg), msg)
            self.assertEqual(bridge._strip_agent_prefix('**Morgan → **Cameron**\nHello'), 'Hello')

    def test_human_message_resets_agent_talk_cap_and_replay_is_deduped(self):
        # v13.8: cap blocked a pair for 10 minutes even after James
        # said continue, and a redelivered MESSAGE_CREATE could
        # be answered twice.
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hello back.']), scope='Morgan')
            # Fill the cap file, then a human message resets it.
            talk = Path(root) / 'work' / 'discord-agent-talk.json'
            talk.write_text('{"Cameron-Morgan": {"count": 6, "ts": 9999999999}}')
            bridge.handle_message(_message(STAFF_CHANNEL, 'Hello'), SHARED_TOKEN)
            self.assertEqual(__import__('json').loads(talk.read_text()), {})
            calls_after_first = len(bridge.calls)
            self.assertGreater(calls_after_first, 0)
            # Same message id again: deduped, no new api calls.
            bridge.handle_message(_message(STAFF_CHANNEL, 'Hello'), SHARED_TOKEN)
            self.assertEqual(len(bridge.calls), calls_after_first)

class DiscordIdentityTests(unittest.TestCase):
    """@jay2k03 is James the CEO, @jauneemiles is Jaunee the VP."""

    def test_speaker_for_by_id_and_username(self):
        bridge = DiscordBridge.__new__(DiscordBridge)
        self.assertEqual(bridge.speaker_for({'id': '810500798655102976', 'username': 'someone'}), 'James, the CEO')
        self.assertEqual(bridge.speaker_for({'id': '1563607455810715681', 'username': 'someone'}), 'Jaunee, the Vice President')
        self.assertEqual(bridge.speaker_for({'id': '999', 'username': 'JAY2K03'}), 'James, the CEO')
        self.assertEqual(bridge.speaker_for({'id': '999', 'username': 'JauneeMiles'}), 'Jaunee, the Vice President')
        self.assertEqual(bridge.speaker_for({'id': '999', 'username': 'stranger'}), '')

    def test_voice_speaker_for_matches_bridge_mapping(self):
        self.assertEqual(voice_speaker_for('810500798655102976'), 'James, the CEO')
        self.assertEqual(voice_speaker_for('1563607455810715681'), 'Jaunee, the Vice President')
        self.assertEqual(voice_speaker_for('', 'jay2k03'), 'James, the CEO')
        self.assertEqual(voice_speaker_for('999'), '')


class PerAgentCommandsTests(unittest.TestCase):
    """Every agent app gets slash commands, not just Morgan's."""

    def _voice_interaction(self, message):
        return {'type': 2, 'id': '777', 'token': 'tok',
                'data': {'name': 'voice', 'options': [{'name': 'message', 'value': message}]},
                'channel_id': STAFF_CHANNEL,
                'member': {'user': {'id': 'u1', 'bot': False}}}

    def test_scoped_voice_answers_as_scope_not_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Refund policy is ready.']), scope='Avery')
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(self._voice_interaction('Refund policy done?'), AVERY_TOKEN)
            self.assertEqual(bridge.chat.calls[0]['agent'], 'Avery')

    def test_scoped_voice_name_prefix_wins_over_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Refund policy is ready.']), scope='Avery')
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(self._voice_interaction('Cameron: refund policy done?'), AVERY_TOKEN)
            self.assertEqual(bridge.chat.calls[0]['agent'], 'Cameron')

    def test_scoped_bridge_registers_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat([]), scope='Avery')
            bridge._maybe_register_commands(AVERY_TOKEN)
            puts = [c for c in bridge.calls if c['method'] == 'PUT']
            self.assertEqual(len(puts), 1)
            self.assertEqual(puts[0]['path'], '/applications/999/commands')
            self.assertEqual([c['name'] for c in puts[0]['json']], ['voice', 'morgan', 'avery', 'jordan', 'cameron', 'help', 'join-voice', 'leave-voice'])

    def test_voice_supervisor_is_shared_across_bridges(self):
        from staff.discord_bridge import DiscordBridge as _DB
        fake = object()
        old = getattr(_DB, '_shared_voice_supervisor', None)
        try:
            _DB._shared_voice_supervisor = fake
            with tempfile.TemporaryDirectory() as tmp:
                root = _root_with_env(tmp)
                morgan = CapturingBridge(root, FakeChat([]), scope='Morgan')
                avery = CapturingBridge(root, FakeChat([]), scope='Avery')
                self.assertIs(morgan.voice_supervisor(), fake)
                self.assertIs(avery.voice_supervisor(), fake)
        finally:
            _DB._shared_voice_supervisor = old


class VoiceEveryoneTests(unittest.TestCase):
    """ /voice with everyone-language fans out; /voice Morgan stays single."""

    def test_voice_everyone_fans_out_to_all_four(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.', 'Hi, I am Avery.', 'Hi, I am Jordan.', 'Hi, I am Cameron.']), scope='Morgan')
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(self._voice('introduce yourselves'), SHARED_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan', 'Avery', 'Jordan', 'Cameron'])
            request_ids = [c['request_id'] for c in bridge.chat.calls]
            self.assertEqual(len(set(request_ids)), 4)
            # Regression: AgentChat.ask only accepts a UUID or
            # discord:<digits> -- a suffixed id like discord:<id>:morgan
            # fails validation and makes every fan-out agent error.
            for request_id in request_ids:
                self.assertRegex(request_id, r'^(?:[a-f0-9-]{36}|discord:\d+)$')
            followups = [c for c in bridge.calls if c['method'] == 'POST' and '/webhooks/' in c['path']]
            self.assertEqual(len(followups), 4)

    def test_voice_everyone_word_variants(self):
        for message in ('everyone, what is the launch status?', 'everybody, introduce yourselves', 'all of you, say hello'):
            with tempfile.TemporaryDirectory() as tmp:
                root = _root_with_env(tmp)
                bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.', 'Hi, I am Avery.', 'Hi, I am Jordan.', 'Hi, I am Cameron.']), scope='Morgan')
                with patch('staff.voice.speak', side_effect=_speak_stub):
                    bridge.handle_interaction(self._voice(message), SHARED_TOKEN)
                self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan', 'Avery', 'Jordan', 'Cameron'], message)

    def test_voice_named_agent_stays_single_even_with_everyone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.']), scope='Avery')
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(self._voice('Morgan: introduce yourselves to everyone'), AVERY_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan'])

    def test_voice_singular_introduce_yourself_does_not_fan_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Avery.']), scope='Avery')
            with patch('staff.voice.speak', side_effect=_speak_stub):
                bridge.handle_interaction(self._voice('introduce yourself'), AVERY_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Avery'])

    def _voice(self, message):
        return {'type': 2, 'id': '777', 'token': 'tok',
                'data': {'name': 'voice', 'options': [{'name': 'message', 'value': message}]},
                'channel_id': STAFF_CHANNEL,
                'member': {'user': {'id': 'u1', 'bot': False}}}


class VoiceJoinGreetingTests(unittest.TestCase):
    """Joining a voice call must greet, not sit silent until a turn."""

    def test_join_greets_and_logs(self):
        import asyncio
        from staff.discord_voice import DiscordVoiceSupervisor
        played = []
        logged = []

        class FakeSession:
            def __init__(self, supervisor, agent, guild_id, channel_id, text_channel):
                self.supervisor = supervisor
                self.root = supervisor.root
                self.agent = agent
                self.loop = asyncio.get_running_loop()
                self.channel_id = channel_id

            async def start(self):
                pass

            async def start_live(self):
                return False

            def _debug(self, kind, data=None):
                pass

            def log(self, kind, text, provider=None):
                logged.append((kind, text))

            async def _play(self, data):
                played.append(data)

            def _post_text(self, text):
                pass

        async def run_case(tmp):
            supervisor = DiscordVoiceSupervisor(Path(tmp), FakeChat([]), None)
            supervisor.loop = asyncio.get_running_loop()
            with patch('staff.discord_voice.VoiceSession', FakeSession), \
                    patch('staff.voice.speak', return_value={'data': b'OggS-greet'}):
                await supervisor._do_join('Morgan', '777', VOICE_CHANNEL, STAFF_CHANNEL)
            return supervisor

        with tempfile.TemporaryDirectory() as tmp:
            supervisor = asyncio.run(run_case(tmp))
        self.assertIn('Morgan', supervisor.sessions)
        self.assertEqual(played, [b'OggS-greet'])
        self.assertTrue(any(kind == 'discord-call-join' for kind, _ in logged))


class StaffFloorEveryoneTests(unittest.TestCase):
    """Plain everyone messages in the staff floor (general chat) fan out."""

    def test_staff_floor_everyone_fans_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.', 'Hi, I am Avery.', 'Hi, I am Jordan.', 'Hi, I am Cameron.']), scope='Morgan')
            bridge.handle_message(_message(STAFF_CHANNEL, 'Hey everyone, introduce yourselves'), SHARED_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan', 'Avery', 'Jordan', 'Cameron'])
            posts = [c for c in bridge.calls if c['method'] == 'POST' and '/channels/' in c['path'] and '/messages' in c['path']]
            self.assertEqual(len(posts), 4)
            for request_id in [c['request_id'] for c in bridge.chat.calls]:
                self.assertRegex(request_id, r'^(?:[a-f0-9-]{36}|discord:\d+)$')

    def test_agent_channel_everyone_stays_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Avery.']), scope='Avery')
            bridge.handle_message(_message(AVERY_CHANNEL, 'Hey everyone, introduce yourselves'), AVERY_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Avery'])

    def test_staff_floor_named_agent_stays_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.']), scope='Morgan')
            bridge.handle_message(_message(STAFF_CHANNEL, 'Morgan: tell everyone about the launch'), SHARED_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan'])

    def test_staff_floor_singular_stays_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            bridge = CapturingBridge(root, FakeChat(['Hi, I am Morgan.']), scope='Morgan')
            bridge.handle_message(_message(STAFF_CHANNEL, 'introduce yourself'), SHARED_TOKEN)
            self.assertEqual([c['agent'] for c in bridge.chat.calls], ['Morgan'])

    def test_handle_message_passes_speaker_to_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat(['Hi James.'])
            bridge = CapturingBridge(root, chat, scope='Morgan')
            msg = _message(STAFF_CHANNEL, 'Hello')
            msg['author'] = {'id': '810500798655102976', 'username': 'jay2k03', 'bot': False}
            bridge.handle_message(msg, SHARED_TOKEN)
            self.assertEqual(chat.calls[0]['speaker'], 'James, the CEO')
        with tempfile.TemporaryDirectory() as tmp:
            root = _root_with_env(tmp)
            chat = FakeChat(['Hi Jaunee.'])
            bridge = CapturingBridge(root, chat, scope='Morgan')
            msg = _message(STAFF_CHANNEL, 'Hello')
            msg['author'] = {'id': '1563607455810715681', 'username': 'jauneemiles', 'bot': False}
            bridge.handle_message(msg, SHARED_TOKEN)
            self.assertEqual(chat.calls[0]['speaker'], 'Jaunee, the Vice President')
