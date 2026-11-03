"""Gemini Live bridge for Discord voice calls (free tier, no paid APIs).

Replaces the turn-based Whisper -> LLM -> TTS pipeline with a native
speech-to-speech session: Discord audio streams to Gemini Live, Gemini
streams audio back, and its own server-side voice activity detection
handles turn-taking and barge-in (interruption).

Protocol (Google Live API, raw WebSocket, v1beta):
  wss://generativelanguage.googleapis.com/ws/
      google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key=KEY
  First message: {"setup": {model, generationConfig, systemInstruction,
      inputAudioTranscription, outputAudioTranscription}}
  Audio in:  {"realtimeInput": {"audio": {"data": b64, "mimeType": "audio/pcm;rate=16000"}}}
  Audio out: serverContent.modelTurn.parts[].inlineData.data (base64,
      24 kHz mono PCM). serverContent.interrupted=true means stop
      playback and empty the queue. serverContent.turnComplete=true
      ends the turn (and carries the accumulated transcripts).

This module is discord-free on purpose: protocol parsing and audio
math are unit-testable without discord.py, and aiohttp is imported
lazily inside start() so importing this module never fails on a
missing websocket library. The Discord playback source lives in
staff/discord_voice.py, which already imports discord.
"""

import asyncio
import base64
import json
import queue
import struct
import threading
import time

LIVE_WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    "?key={key}"
)
# gemini-3.8-live is the stable Live model (GA Sep 2026) and the named
# replacement for the 2.5 native-audio previews, which retire Nov 17,
# 2026. The 2.5 latest alias is only a fallback if 3.8 setup fails.
LIVE_MODELS = ("gemini-3.8-live", "gemini-2.5-flash-native-audio-latest")

LIVE_ROLES = {
    "Morgan": "Chief Operating Officer",
    "Avery": "Marketing Lead",
    "Jordan": "IT and Storefront Lead",
    "Cameron": "Legal and HR Lead",
}
# Prebuilt Live voices (not the agents' previous TTS voices, which the
# Live API cannot use). Morgan is warm; the three male agents get
# firm/informative voices.
LIVE_VOICES = {
    "Morgan": "Sulafat",
    "Avery": "Puck",
    "Jordan": "Charon",
    "Cameron": "Orus",
}

FRAME_BYTES_48K_STEREO = 3840  # 20 ms of 48 kHz stereo s16le
FRAME_BYTES_16K_MONO = 640  # 20 ms of 16 kHz mono s16le
SILENCE_CHUNK_16K = b"\x00" * FRAME_BYTES_16K_MONO


def live_system_instruction(agent, speaker_name):
    role = LIVE_ROLES.get(agent, "staff agent")
    who = speaker_name or "James"
    return (
        "You are " + agent + ", " + role + " at Onyx & Ink. "
        "You are speaking in a live Discord voice call with " + who + ". "
        "Address them by first name, never refer to them in the third person. "
        "Keep replies short and conversational, 1-3 sentences, plain spoken "
        "text, no formatting or lists, unless they ask for more detail. "
        "Answer simple questions directly and immediately -- for example, "
        "if asked what two plus two is, say four. "
        "You are a voice, not a text assistant: do not read out URLs, code, "
        "or punctuation. If you cannot make out what was said, say so "
        "briefly and ask them to repeat it."
    )


def build_setup_message(agent, speaker_name, model, with_transcriptions=True):
    """One setup dict for a Live session attempt."""
    setup = {
        "model": "models/" + model,
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": LIVE_VOICES.get(agent, "Sulafat"),
                    },
                },
            },
        },
        "systemInstruction": {
            "parts": [{"text": live_system_instruction(agent, speaker_name)}],
        },
    }
    if with_transcriptions:
        setup["inputAudioTranscription"] = {}
        setup["outputAudioTranscription"] = {}
    return {"setup": setup}


def parse_server_message(message):
    """Parse one Live server message into a list of (event, payload).

    Events: setup_complete, audio (24 kHz mono PCM bytes), interrupted,
    turn_complete, input_transcript (str), output_transcript (str),
    go_away (seconds or None), usage (dict). Unknown messages yield [].
    """
    events = []
    if not isinstance(message, dict):
        return events
    if "setupComplete" in message:
        events.append(("setup_complete", None))
    if "goAway" in message:
        go = message.get("goAway") or {}
        events.append(("go_away", go.get("timeLeft")))
    if "usageMetadata" in message:
        events.append(("usage", message.get("usageMetadata")))
    content = message.get("serverContent")
    if not isinstance(content, dict):
        return events
    if content.get("interrupted"):
        events.append(("interrupted", None))
    turn = content.get("modelTurn")
    if isinstance(turn, dict):
        for part in turn.get("parts") or []:
            data = (part.get("inlineData") or {}).get("data")
            if data:
                try:
                    events.append(("audio", base64.b64decode(data)))
                except Exception:
                    pass
    for key, event in (("inputTranscription", "input_transcript"),
                       ("outputTranscription", "output_transcript")):
        text = (content.get(key) or {}).get("text")
        if text:
            events.append((event, text))
    if content.get("turnComplete"):
        events.append(("turn_complete", None))
    return events


def downmix_pcm48_stereo_to_16k_mono(pcm48):
    """48 kHz stereo s16le -> 16 kHz mono s16le.

    Same math as staff/discord_voice.py (every third frame, channels
    averaged). Kept here so this module stays discord-independent.
    """
    frames = len(pcm48) // 4
    out = bytearray()
    for i in range(0, frames, 3):
        left, right = struct.unpack_from("<hh", pcm48, i * 4)
        out += struct.pack("<h", (left + right) // 2)
    return bytes(out)


def upsample_24k_mono_to_48k_stereo(pcm24):
    """24 kHz mono s16le -> 48 kHz stereo s16le, by linear interpolation.

    Each input sample becomes two output frames: the sample itself and
    the midpoint to the next sample (last sample duplicated). Each
    frame is duplicated to left and right. 960 input bytes (20 ms) map
    exactly to one 3840-byte Discord frame.
    """
    count = len(pcm24) // 2
    if count == 0:
        return b""
    samples = struct.unpack("<%dh" % count, pcm24[:count * 2])
    out = bytearray()
    for i, sample in enumerate(samples):
        out += struct.pack("<hh", sample, sample)
        nxt = samples[i + 1] if i + 1 < count else sample
        out += struct.pack("<hh", (sample + nxt) // 2, (sample + nxt) // 2)
    return bytes(out)


class LivePlayback:
    """Thread-safe queue of 48 kHz stereo PCM for a Discord AudioSource.

    read_frame() always returns exactly one 20 ms frame (3840 bytes):
    real audio while queued, silence padding for a partial tail, and
    silence when empty, so a live source never ends mid-call. clear()
    is the interruption path: it drops queued audio at once.
    """

    def __init__(self):
        self._buf = bytearray()
        self._lock = threading.Lock()

    def put_pcm24(self, pcm24):
        if not pcm24:
            return
        with self._lock:
            self._buf += upsample_24k_mono_to_48k_stereo(pcm24)

    def read_frame(self):
        with self._lock:
            if len(self._buf) >= FRAME_BYTES_48K_STEREO:
                frame = bytes(self._buf[:FRAME_BYTES_48K_STEREO])
                del self._buf[:FRAME_BYTES_48K_STEREO]
                return frame
            frame = bytes(self._buf)
            self._buf.clear()
            return frame + b"\x00" * (FRAME_BYTES_48K_STEREO - len(frame))

    def clear(self):
        with self._lock:
            self._buf.clear()

    def buffered_ms(self):
        with self._lock:
            return len(self._buf) // 192  # 48k stereo = 192 bytes/ms


class GeminiLiveSession:
    """One Gemini Live WebSocket session, driven by the supervisor loop.

    Callbacks (all invoked on the loop thread):
      on_audio(pcm24) -- one chunk of 24 kHz mono PCM per server part
      on_interrupted() -- server says stop playback, queue emptied by caller
      on_turn_transcripts(input_text, output_text) -- on turnComplete
      on_closed(reason) -- websocket closed / dropped; caller falls back
      debug(kind, data) -- diagnostic log lines (may be None)
    """

    def __init__(self, agent, speaker_name, on_audio, on_interrupted,
                 on_turn_transcripts, on_closed, debug=None):
        self.agent = agent
        self.speaker_name = speaker_name
        self.on_audio = on_audio
        self.on_interrupted = on_interrupted
        self.on_turn_transcripts = on_turn_transcripts
        self.on_closed = on_closed
        self.debug = debug
        self.send_queue = None
        self.model = None
        self._session = None
        self._ws = None
        self._sender_task = None
        self._receiver_task = None
        self._closed = False
        self._setup_at = None
        self._first_audio_at = None
        self._in_parts = []
        self._out_parts = []

    def _log(self, kind, data=None):
        if self.debug:
            try:
                self.debug(kind, data or {})
            except Exception:
                pass

    def send_audio_nowait(self, pcm16k):
        """Thread-safe: called via loop.call_soon_threadsafe from the
        consumer thread. Drops the oldest chunk if the queue is full,
        so a slow socket can never grow memory without bound."""
        if self.send_queue is None or not pcm16k:
            return
        try:
            if self.send_queue.full():
                try:
                    self.send_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.send_queue.put_nowait(("audio", pcm16k))
        except Exception:
            pass

    async def send_text(self, text):
        if self.send_queue is not None and text:
            try:
                self.send_queue.put_nowait(("text", text))
            except Exception:
                pass

    async def start(self, api_key):
        """Connect and set up, trying models in order. True on success."""
        import aiohttp

        self.send_queue = asyncio.Queue(maxsize=200)
        for model in LIVE_MODELS:
            for with_transcriptions in (True, False):
                try:
                    self._session = aiohttp.ClientSession()
                    self._ws = await self._session.ws_connect(
                        LIVE_WS_URL.format(key=api_key), heartbeat=30,
                        timeout=aiohttp.ClientTimeout(total=30))
                    await self._ws.send_json(
                        build_setup_message(self.agent, self.speaker_name,
                                            model, with_transcriptions))
                    if await self._wait_setup_complete():
                        self.model = model
                        self._setup_at = time.monotonic()
                        self._log("live_started", {"model": model})
                        self._sender_task = asyncio.ensure_future(self._sender())
                        self._receiver_task = asyncio.ensure_future(self._receiver())
                        return True
                    self._log("live_attempt_no_setup", {
                        "model": model,
                        "with_transcriptions": with_transcriptions})
                except Exception as error:
                    self._log("live_attempt_failed", {
                        "model": model,
                        "with_transcriptions": with_transcriptions,
                        "error": str(error)[:180]})
                await self._close_ws()
        return False

    async def _wait_setup_complete(self):
        import aiohttp

        try:
            while True:
                msg = await asyncio.wait_for(self._ws.receive(), timeout=20)
                if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    # Live sends server messages as BINARY frames, not
                    # TEXT: checking TEXT only made setupComplete
                    # invisible and every session "fail" silently.
                    raw = msg.data
                    if isinstance(raw, (bytes, bytearray)):
                        raw = raw.decode("utf-8", "replace")
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        continue
                    if "setupComplete" in parsed:
                        return True
                    if "goAway" in parsed:
                        self._log("live_go_away_during_setup", {})
                        return False
                elif msg.type in (aiohttp.WSMsgType.CLOSE,
                                  aiohttp.WSMsgType.CLOSED,
                                  aiohttp.WSMsgType.ERROR):
                    self._log("live_setup_closed", {
                        "type": str(msg.type),
                        "data": str(msg.data)[:180],
                        "extra": str(getattr(msg, "extra", None))[:180]})
                    return False
        except (asyncio.TimeoutError, Exception) as error:
            self._log("live_setup_wait_failed", {"error": str(error)[:180]})
            return False

    async def _sender(self):
        import aiohttp

        sent_chunks = 0
        try:
            while True:
                try:
                    kind, payload = await asyncio.wait_for(
                        self.send_queue.get(), timeout=0.02)
                except asyncio.TimeoutError:
                    # Continuous stream, not bursts: Live's server VAD
                    # can only detect end-of-speech from silence in
                    # the stream. Discord only sends packets while
                    # someone speaks, so without a silence filler a
                    # burst of speech never ends a turn and Live
                    # never replies -- exactly the last call, where
                    # 500+ packets went in and nothing came back.
                    # A 20 ms silence chunk every 20 ms of idleness
                    # is what a real mic client sends.
                    await self._ws.send_json({
                        "realtimeInput": {
                            "audio": {
                                "data": base64.b64encode(SILENCE_CHUNK_16K).decode(),
                                "mimeType": "audio/pcm;rate=16000",
                            },
                        },
                    })
                    continue
                if kind == "audio":
                    sent_chunks += 1
                    if sent_chunks == 1:
                        self._log("live_audio_sent", {})
                    if sent_chunks % 500 == 0:
                        self._log("live_sent", {"chunks": sent_chunks})
                    await self._ws.send_json({
                        "realtimeInput": {
                            "audio": {
                                "data": base64.b64encode(payload).decode(),
                                "mimeType": "audio/pcm;rate=16000",
                            },
                        },
                    })
                elif kind == "text":
                    await self._ws.send_json({
                        "realtimeInput": {"text": payload},
                    })
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._log("live_sender_failed", {"error": str(error)[:180]})
            self._on_close("sender_failed")

    async def _receiver(self):
        import aiohttp

        try:
            async for msg in self._ws:
                if msg.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                    if msg.type in (aiohttp.WSMsgType.CLOSE,
                                    aiohttp.WSMsgType.CLOSED,
                                    aiohttp.WSMsgType.ERROR):
                        break
                    continue
                raw = msg.data
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw)
                except Exception:
                    continue
                for event, payload in parse_server_message(parsed):
                    if event == "audio":
                        if self._first_audio_at is None and self._setup_at:
                            self._first_audio_at = time.monotonic()
                            self._log("live_first_audio", {
                                "ms_from_setup": int(
                                    (self._first_audio_at - self._setup_at) * 1000)})
                        try:
                            self.on_audio(payload)
                        except Exception:
                            pass
                    elif event == "interrupted":
                        self._log("live_interrupted", {})
                        try:
                            self.on_interrupted()
                        except Exception:
                            pass
                    elif event == "input_transcript":
                        self._log("live_input_transcript", {"text": payload})
                        self._in_parts.append(payload)
                    elif event == "output_transcript":
                        self._log("live_output_transcript", {"text": payload})
                        self._out_parts.append(payload)
                    elif event == "turn_complete":
                        in_text = "".join(self._in_parts).strip()
                        out_text = "".join(self._out_parts).strip()
                        self._in_parts = []
                        self._out_parts = []
                        if in_text or out_text:
                            try:
                                self.on_turn_transcripts(in_text, out_text)
                            except Exception:
                                pass
                    elif event == "go_away":
                        self._log("live_go_away", {"time_left": str(payload)})
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._log("live_receiver_failed", {"error": str(error)[:180]})
        self._on_close("receiver_ended")

    def _on_close(self, reason):
        if self._closed:
            return
        self._closed = True
        self._log("live_closed", {"reason": reason})
        try:
            self.on_closed(reason)
        except Exception:
            pass

    async def _close_ws(self):
        try:
            if self._ws is not None:
                await self._ws.close()
        except Exception:
            pass
        try:
            if self._session is not None:
                await self._session.close()
        except Exception:
            pass
        self._ws = None
        self._session = None

    async def close(self):
        self._closed = True
        for task in (self._sender_task, self._receiver_task):
            if task is not None and not task.done():
                task.cancel()
        await self._close_ws()
