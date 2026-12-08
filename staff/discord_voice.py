"""Discord voice calls: one agent per call, listening while talking.

A VoiceSession is one agent in one voice channel. The agent hears
through discord-ext-voice-recv, answers through the same ask()/speak()
path as text chats, and plays the reply back into the channel. The
microphone never closes while the agent talks: speech detected during
playback stops the playback at once, and the reply to the interruption
comes once the user finishes speaking.

Threading shape, because discord.py is asyncio and everything else
here is synchronous: the supervisor owns one asyncio loop in a daemon
thread. The receive sink only queues raw audio and returns. A consumer
thread turns queued audio into turn events and hands them to the loop
with call_soon_threadsafe, so every discord.py call happens on the
loop thread. ask()/speak() run in executor threads so the loop never
blocks on a model call.
"""

import asyncio
import json
import queue
import re
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from pathlib import Path

from dotenv import dotenv_values

STAFF = ("Morgan", "Avery", "Jordan", "Cameron")
CALL_SUFFIX = (
    "You are speaking in a live voice call. Keep your reply short and "
    "conversational, under about 120 words, plain spoken text, no "
    "formatting or lists. Never read a tool or action result out loud: "
    "if you used a tool, the full result is posted in the text channel, "
    "so just say it is there instead of repeating it. "
    "A meeting is a structured voice call you lead: you open with the "
    "topic, ask each agent for a short update in turn by name, thank "
    "each one, and close with a one-sentence summary and next steps. "
    "Morgan runs meetings; the other agents give updates when asked. "
    "A brief is a short spoken status summary, about 30 to 60 seconds: "
    "what is done, what is blocked, and what is next, for one topic. "
    "When James asks for a brief, give it in your own words from what "
    "you know, and say plainly what you do not know instead of guessing. "
    "You can share files in the call: if James asks you to share or show "
    "a slide, doc, sheet, image or design, say you will post it in chat "
    "and it will appear there; during a presentation, say next slide to "
    "advance, previous slide to go back, or go to slide N to jump."
)
INTERRUPTION_NOTE = (
    "Your previous reply was cut off because the user spoke over you. "
    "Do not repeat it; answer what they just said."
)
STOP_WORDS = {"stop", "please stop", "stop please", "be quiet", "quiet"}

# Discord speaker identity, mirrored from staff/discord_bridge.py so
# voice-call turns can address James and Jaunee by name too.
# @jay2k03 is James the CEO, @jauneemiles is Jaunee the VP.
VOICE_SPEAKERS_BY_ID = {
    '810500798655102976': 'James, the CEO',
    '1563607455810715681': 'Jaunee, the Vice President',
    # Staff bots, so agents can speak and answer each other in voice.
    '1566084731571933294': 'Morgan, the Chief Operating Officer',
    '1566084814824538333': 'Avery, the Marketing Lead',
    '1559988287333203970': 'Jordan, the IT and Storefront Lead',
    '1566084948249673819': 'Cameron, the Legal and HR Lead',
}

STAFF_BOT_IDS = {
    '1566084731571933294': 'Morgan',
    '1566084814824538333': 'Avery',
    '1559988287333203970': 'Jordan',
    '1566084948249673819': 'Cameron',
}

# Humans an agent can call on Discord voice (Nov 13, 2026): James the CEO
# and Jaunee the VP. A bot cannot ring a user, so the bridge joins the
# agent(s) to the voice channel and DMs the person an invitation to join.
HUMAN_VOICE_IDS = {
    'James': '810500798655102976',
    'Jaunee': '1563607455810715681',
}

VOICE_AGENT_TURN_CAP = 12
VOICE_AUTONOMOUS_MAX_SECONDS = 1800


def _split_discord_chunks(text, limit=1900):
    """Split a message into Discord-sized chunks (pure, unit-tested)."""
    text = (text or "").strip()
    if not text:
        return []
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


def _normalize_tool_request(text):
    import re as _re
    return _re.sub(r'[^a-z0-9 ]+', ' ', (text or '').lower()).strip()


def is_duplicate_tool_request(transcript, running):
    """True if this tool request is already running (v13.1).

    Normalised equality, or the same first 40 characters, so a
    repeated "create that slideshow" while the first one is still
    building does not start a second, duplicate deck.
    """
    norm = _normalize_tool_request(transcript)
    if not norm:
        return False
    for item in running or []:
        run = _normalize_tool_request(item)
        if norm == run or (len(norm) >= 20 and norm[:40] == run[:40]):
            return True
    return False


NO_SPEECH_PATTERNS = (
    "couldn't quite make that out",
    "could not make out that last bit",
    "couldn't make that out",
    "i could not make out",
)


def is_no_speech_note(transcript):
    """True for a spoken 'I couldn't understand' note (v13.3)."""
    text = (transcript or '').lower()
    return any(p in text for p in NO_SPEECH_PATTERNS)



# --- Voice sharing / presenting (Nov 13, 2026) ---
_SHARE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf', '.pptx',
               '.ppt', '.docx', '.doc', '.xlsx', '.xls', '.csv', '.mp3',
               '.mp4', '.mov', '.svg', '.txt', '.md'}
_SHARE_DIRS = ('work', 'reports', 'work/artifacts')


def find_shareable_file(root, name):
    """Find a shareable file by (partial) name in the known folders.

    Searches work/, reports/ and work/artifacts/ for a file whose name
    contains `name` (case-insensitive) with a shareable extension.
    Prefers an exact-name match, then the shortest path. Returns a
    pathlib.Path or None. Also returns a directory (a slide deck folder)
    when the name matches a folder containing slide images.
    """
    from pathlib import Path as _Path
    import re as _re
    root = _Path(root)
    needle = _re.sub(r'[^a-z0-9]+', ' ', str(name or '').lower()).strip()
    if not needle:
        return None
    words = [w for w in needle.split() if len(w) > 1]
    best = None
    best_score = -1
    for rel in _SHARE_DIRS:
        base = root / rel
        if not base.exists():
            continue
        for p in base.rglob('*'):
            if p.is_dir():
                slides = list_deck_slides(p)
                if slides and needle in _re.sub(r'[^a-z0-9]+', ' ', p.name.lower()):
                    return p
                continue
            if p.suffix.lower() not in _SHARE_EXTS:
                continue
            lname = _re.sub(r'[^a-z0-9]+', ' ', p.stem.lower()).strip()
            if needle == lname:
                return p
            score = sum(1 for w in words if w in lname)
            if score and score == len(words):
                # All words present: prefer the shortest, most exact path.
                s = score * 100 - len(str(p))
                if s > best_score:
                    best_score, best = s, p
    return best


def list_deck_slides(dirpath):
    """Slide images inside a folder, sorted by name (a presentation deck)."""
    from pathlib import Path as _Path
    p = _Path(dirpath)
    if not p.is_dir():
        return []
    imgs = [q for q in sorted(p.iterdir())
            if q.is_file() and q.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'}]
    return imgs


def _parse_share_command(transcript):
    """Parse a voice share/present command. Returns (kind, arg) or None.

    kinds: 'share' (name), 'present' (name), 'next', 'prev', 'goto' (n).
    """
    import re as _re
    t = (transcript or '').strip().lower()
    m = _re.search(r'\b(?:go to|jump to)\s+slide\s+(\d+)', t)
    if m:
        return ('goto', int(m.group(1)))
    m = _re.search(r'\bslide\s+(\d+)\s*$', t)
    if m and _re.search(r'\b(?:show|go|open)\b', t):
        return ('goto', int(m.group(1)))
    if _re.search(r'\bnext\s+slide\b', t):
        return ('next', None)
    if _re.search(r'\b(?:previous|prev|last)\s+slide\b', t) or _re.search(r'\bgo\s+back\b.*\bslide\b', t):
        return ('prev', None)
    m = _re.search(r'\b(?:present|start)\b[^.]{0,40}?\b(?:presentation|deck|slideshow)\b\s*(?:on|about|for|called)?\s*(.*)', t)
    if m:
        name = (m.group(1) or '').strip(' .!,?')
        return ('present', name)
    m = _re.search(r'\bpresent\b\s+(?:the\s+)?(.{2,80})$', t)
    if m:
        return ('present', m.group(1).strip(' .!,?'))
    m = _re.search(r'\b(?:share|show|send|post)\b\s+(?:me\s+)?(?:the\s+)?(.{2,80})$', t)
    if m:
        name = m.group(1).strip(' .!,?')
        # Not a share if it is a creation request (handled by the design
        # tool path instead): "show me five tumbler designs".
        if _re.search(r'\b(?:five|\d+)\b.*\bdesign', name):
            return None
        if _re.search(r'^(a|an|some|five|new)\b.*\bdesign', name):
            return None
        return ('share', name)
    return None


def voice_tool_intent(transcript):
    """True for a design request the fast voice path cannot do.

    'Get me five Christmas tumbler designs' is the case that
    slipped through: needs_tools() needs create/make/generate,
    so 'get' fell to the fast path, which then claimed it could
    not create designs and suggested a (nonexistent) creative
    team. A request verb + a design noun routes to the tool
    path, where the design tool actually runs.
    """
    text = (transcript or '').lower()
    verb = re.search(r'\b(?:get|make|create|generate|show|give|design|build|produce|do)\b', text)
    noun = re.search(r'\b(?:design\w*|mock\s?-?\s?up\w*|tumbler\w*|image\w*|graphic\w*|artwork\w*|logo\w*)\b', text)
    return bool(verb and noun)


def voice_agent_turn_allowed(count, cap=VOICE_AGENT_TURN_CAP):
    """True while agent-to-agent voice exchanges stay under the cap."""
    return count < cap


def _discord_post_message(token, channel_id, content):
    """Post one Discord message via requests, not urllib.

    v13 root cause: urllib's default User-Agent gets a 403 from
    Discord's API from this egress (proven: the same token and
    channel return 200 via requests with a normal User-Agent, and
    403 via urllib). Every _post_text 403 before v13 was this, not
    a permission problem -- which is why voice text notes, greeting
    fallbacks, and task-result messages never landed.
    Returns True on success, False otherwise; never raises.
    """
    if not token or not channel_id:
        return False
    try:
        import requests as _requests
        resp = _requests.post(
            "https://discord.com/api/v10/channels/" + str(channel_id) + "/messages",
            headers={"Authorization": "Bot " + token, "Content-Type": "application/json",
                     "User-Agent": "OnyxAndInkStaff/1.0"},
            json={"content": content, "allowed_mentions": {"parse": []}}, timeout=15)
        return resp.status_code in (200, 201)
    except Exception:
        return False
VOICE_SPEAKERS_BY_USERNAME = {
    'jay2k03': 'James, the CEO',
    'jauneemiles': 'Jaunee, the Vice President',
}


def voice_speaker_for(user_id='', username=''):
    speaker = VOICE_SPEAKERS_BY_ID.get(str(user_id))
    if speaker:
        return speaker
    return VOICE_SPEAKERS_BY_USERNAME.get(str(username).lower(), '')
FRAME_BYTES = 640  # 20 ms of 16 kHz mono s16le audio


def downmix_pcm48_stereo_to_16k_mono(pcm48):
    """48 kHz stereo s16le -> 16 kHz mono s16le, for webrtcvad.

    Naive decimation (every third frame, channels averaged). It aliases
    high frequencies, but the VAD only needs speech presence, not
    fidelity, and this keeps the pipeline dependency-free.
    """
    frames = len(pcm48) // 4
    out = bytearray()
    for i in range(0, frames, 3):
        left, right = struct.unpack_from("<hh", pcm48, i * 4)
        out += struct.pack("<h", (left + right) // 2)
    return bytes(out)


VOICE_ROLES = {
    "Morgan": "Chief Operating Officer",
    "Avery": "Marketing Lead",
    "Jordan": "IT and Storefront Lead",
    "Cameron": "Legal and HR Lead",
}

# Voice-only grounding rule (v12.2): the fast voice path has NO
# email, Notion, file, or roster access and cannot send anything.
# Without this, the model fills gaps with plausible inventions --
# e.g. Avery inventing a "creative team" of Maya (art director)
# and Leo (copywriter), emails "sent this morning", and a Notion
# doc "Q3 Strategy Updates", none of which exist anywhere in the
# staff code or work files (scan proved it: those names appear
# only in Avery's own voice-call replies).
VOICE_LIMITS = (
    "Voice-only limits: you have no email, Notion, file, or team-roster "
    "access in this call, and you cannot send, attach, tag, or reschedule "
    "anything. The only staff are Morgan (Chief Operating Officer), Avery "
    "(Marketing Lead), Jordan (IT and Storefront Lead), and Cameron "
    "(Legal and HR Lead), plus James (CEO) and Jaunee (VP). There is no creative team, design team, or any other team, and never suggest sending work to one. Never invent "
    "people, emails, documents, links, or completed actions. If you cannot "
    "verify something, say plainly that you do not have a record of it "
    "in this call, instead of agreeing with a leading question."
)


def split_sentences(text):
    """Split spoken text on sentence ends, keeping the punctuation."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p.strip()]


def voice_answer_gemini(root, agent, transcript, speaker_name='', interrupted=False):
    """Fast voice answer: direct Gemini Flash, no CrewAI, no tools, no DB.

    chat.ask() builds a long system prompt, pulls project context and
    history, and runs the OpenRouter model ladder -- that is why a
    voice reply took ~20 s. A live call needs a short answer fast:
    one direct model call, under 200 output tokens, plain speech.
    Raises on any failure so the caller can fall back to chat.ask().
    """
    import json as _json
    import urllib.error as _urlerr
    import urllib.request as _urlreq
    from staff.voice import _gemini_api_key
    key = _gemini_api_key(root)
    if not key:
        raise RuntimeError('Gemini API key is not configured.')
    who = speaker_name or 'the CEO'
    role = VOICE_ROLES.get(agent, 'staff agent')
    prompt = (
        'You are ' + agent + ', ' + role + ' of Onyx & Ink, '
        'speaking in a live voice call with ' + who + '. '
        'Keep your reply short and conversational, plain spoken text, '
        'no formatting, no lists, under 60 words unless asked for more. '
        'Address them by first name when natural. Answer directly.'
    )
    prompt += ' ' + VOICE_LIMITS
    if interrupted:
        prompt += ' Your previous reply was cut off because they spoke over you. Do not repeat it; answer what they just said.'
    body = _json.dumps({
        'contents': [{'parts': [{'text': prompt + '\n\nThey said: ' + transcript}]}],
        'generationConfig': {'temperature': 0.7, 'maxOutputTokens': 200},
    }).encode()
    last_error = None
    for model in ('gemini-3.8-flash', 'gemini-2.5-flash'):
        req = _urlreq.Request(
            'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent',
            data=body, headers={'Content-Type': 'application/json', 'x-goog-api-key': key},
            method='POST')
        try:
            with _urlreq.urlopen(req, timeout=60) as resp:
                payload = _json.loads(resp.read())
        except _urlerr.HTTPError as e:
            if e.code == 404:
                last_error = RuntimeError('Gemini model not found: ' + model)
                continue
            raise RuntimeError('Gemini voice answer failed (HTTP %s).' % e.code)
        parts = ((payload.get('candidates') or [{}])[0].get('content') or {}).get('parts') or []
        text = ''.join(part.get('text', '') for part in parts).strip()
        if text:
            return text
        raise RuntimeError('Gemini voice answer returned no text.')
    raise last_error or RuntimeError('Gemini voice answer failed.')


def extract_complete_sentences(buffer):
    """Pull complete sentences out of a growing LLM stream buffer.

    A sentence only counts once it ends with . ! or ? AND is followed
    by whitespace, so a sentence that might still continue is never
    spoken early. Returns (sentences, remainder). Pure, unit-tested.
    """
    sentences = []
    while True:
        match = re.search(r"^(.*?[.!?])\s+(.*)$", buffer, flags=re.DOTALL)
        if not match:
            break
        sentences.append(match.group(1).strip())
        buffer = match.group(2)
    return sentences, buffer


def _sse_events(resp):
    """Yield (text, finish_reason) per Gemini SSE event.

    v12 diagnostic: the Oct 31 cut-offs were NOT a parser bug.
    Offline proof (diag_latency_proof.py) showed gemini-3.8-flash
    with default (medium) thinking and maxOutputTokens=200 returning
    finishReason=MAX_TOKENS after a few words -- thinking tokens eat
    the output budget. The fix is in the model/thinking config below,
    but every stream now records its final finishReason so a future
    cut-off is diagnosable instead of guessed at.
    """
    for raw in resp:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", "ignore").strip()
        else:
            line = str(raw).strip()
        if not line:
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]":
            continue
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        cand = (payload.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts)
        yield text, cand.get("finishReason")


def _sse_text_chunks(resp):
    """Yield text pieces from a Gemini streamGenerateContent response.

    Accepts SSE lines ("data: {...}") and bare JSON lines, so a
    server that does not honour alt=sse still parses. Yields only
    non-empty text from candidates[0].content.parts[].text.
    """
    for text, _finish in _sse_events(resp):
        if text:
            yield text


_LAST_LLM_STREAM = {}
_LAST_TTS_STREAM = {}


def stream_gemini_answer_sentences(root, agent, transcript, speaker_name="", interrupted=False, stop_flag=None):
    """Stream a fast Gemini answer as complete sentences, as they form.

    v12 (#1 pipeline): gemini-3.5-flash-lite with thinkingLevel
    MINIMAL first -- measured offline 0.76 s to first sentence,
    0.85 s full reply, finishReason STOP, versus gemini-3.8-flash
    at default thinking which hit MAX_TOKENS after a few words
    with a 200-token cap. Fallback is gemini-3.8-flash at LOW
    thinking (measured 1.55 s first sentence, STOP), then
    gemini-2.5-flash. maxOutputTokens is 1000 so thinking can
    never again eat the whole answer budget. Prompt asks for
    1-3 short sentences, most important first, so the first
    sentence is both early and complete.
    Raises if no text arrives at all, so the caller can fall back.
    """
    from staff.voice import _gemini_api_key
    key = _gemini_api_key(root)
    if not key:
        raise RuntimeError("Gemini API key is not configured.")
    who = speaker_name or "the CEO"
    role = VOICE_ROLES.get(agent, "staff agent")
    prompt = (
        "You are " + agent + ", " + role + " of Onyx & Ink, "
        "speaking in a live voice call with " + who + ". "
        "Keep your reply short and conversational, plain spoken text, "
        "no formatting, no lists, under 60 words unless asked for more. "
        "Answer in 1-3 short sentences, most important sentence first. "
        "Address them by first name when natural. Answer directly."
    )
    prompt += " " + VOICE_LIMITS
    if interrupted:
        prompt += " Your previous reply was cut off because they spoke over you. Do not repeat it; answer what they just said."
    last_error = None
    for model, thinking in (("gemini-3.5-flash-lite", "MINIMAL"), ("gemini-3.8-flash", "LOW"), ("gemini-2.5-flash", None)):
        if stop_flag is not None and stop_flag.is_set():
            return
        gen = {"temperature": 0.7, "maxOutputTokens": 1000}
        if thinking:
            gen["thinkingConfig"] = {"thinkingLevel": thinking}
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt + "\n\nThey said: " + transcript}]}],
            "generationConfig": gen,
        }).encode()
        # A 400 for an unsupported thinking level retries the same
        # model without thinking, instead of failing the whole turn.
        attempts = [gen] if not thinking else [gen, {"temperature": 0.7, "maxOutputTokens": 1000}]
        resp = None
        for gen_try in attempts:
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt + "\n\nThey said: " + transcript}]}],
                "generationConfig": gen_try,
            }).encode()
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":streamGenerateContent?alt=sse",
                data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST")
            try:
                resp = urllib.request.urlopen(req, timeout=60)
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    last_error = RuntimeError("Gemini model not found: " + model)
                    resp = None
                    break
                if e.code == 400 and gen_try is not attempts[-1]:
                    continue
                raise RuntimeError("Gemini voice answer failed (HTTP %s)." % e.code)
        if resp is None:
            continue
        yielded_any = False
        buffer = ""
        chunks = 0
        finish = None
        try:
            with resp:
                for text_piece, finish_reason in _sse_events(resp):
                    if stop_flag is not None and stop_flag.is_set():
                        return
                    chunks += 1
                    if finish_reason:
                        finish = finish_reason
                    if not text_piece:
                        continue
                    yielded_any = True
                    buffer += text_piece
                    sentences, buffer = extract_complete_sentences(buffer)
                    for sentence in sentences:
                        yield sentence
        except urllib.error.HTTPError as e:
            raise RuntimeError("Gemini voice answer failed (HTTP %s)." % e.code)
        _LAST_LLM_STREAM.update({"model": model, "chunks": chunks, "finish": finish, "chars": len(buffer)})
        if yielded_any:
            remainder = buffer.strip()
            if remainder:
                yield remainder
            return
        last_error = RuntimeError("Gemini voice answer returned no text.")
    raise last_error or RuntimeError("Gemini voice answer failed.")


def stream_groq_answer_sentences(root, agent, transcript, speaker_name="", interrupted=False, stop_flag=None):
    """Stream a fast Groq answer as complete sentences (#2 pipeline).

    Uses requests, not urllib: the container's urllib path hit a
    Cloudflare 403 (error 1010) from Groq, while requests works.
    Model comes from the existing GROQ_MODEL env value (already
    configured for the staff agents); qwen/qwen3 models get
    reasoning_effort='none', matching staff/model_routing.py, so
    thinking does not eat the reply. Measured offline: first
    sentence 0.28 s, full reply 0.41 s, complete sentences.
    Raises on any failure so the caller falls back to #1 (Gemini).
    """
    import os as _os
    import requests as _requests
    key = _os.environ.get("GROQ_API_KEY", "")
    model = _os.environ.get("GROQ_MODEL", "")
    if not key or not model:
        raise RuntimeError("Groq API key or model is not configured.")
    who = speaker_name or "the CEO"
    role = VOICE_ROLES.get(agent, "staff agent")
    system = (
        "You are " + agent + ", " + role + " of Onyx & Ink, "
        "speaking in a live voice call with " + who + ". "
        "Keep your reply short and conversational, plain spoken text, "
        "no formatting, no lists, under 60 words unless asked for more. "
        "Answer in 1-3 short sentences, most important sentence first. "
        "Address them by first name when natural. Answer directly."
    )
    system += " " + VOICE_LIMITS
    if interrupted:
        system += " Your previous reply was cut off because they spoke over you. Do not repeat it; answer what they just said."
    body = {"model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": transcript}],
            "temperature": 0.7, "max_tokens": 1000, "stream": True}
    if model.startswith("qwen/qwen3"):
        body["reasoning_effort"] = "none"
    try:
        resp = _requests.post("https://api.groq.com/openai/v1/chat/completions",
                              headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                              json=body, timeout=60, stream=True)
    except Exception as e:
        raise RuntimeError("Groq voice answer failed: %s." % type(e).__name__)
    if resp.status_code != 200:
        raise RuntimeError("Groq voice answer failed (HTTP %s)." % resp.status_code)
    yielded_any = False
    buffer = ""
    try:
        for raw in resp.iter_lines():
            if stop_flag is not None and stop_flag.is_set():
                return
            if not raw:
                continue
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except ValueError:
                continue
            delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content", "")
            if not delta:
                continue
            yielded_any = True
            buffer += delta
            sentences, buffer = extract_complete_sentences(buffer)
            for sentence in sentences:
                yield sentence
    finally:
        try:
            resp.close()
        except Exception:
            pass
    if yielded_any:
        remainder = buffer.strip()
        if remainder:
            yield remainder
        return
    raise RuntimeError("Groq voice answer returned no text.")


def _upsample_24k_mono_frame(pcm960):
    """One 20 ms 24 kHz mono frame -> 3840 bytes 48 kHz stereo.

    Linear interpolation (sample doubling would alias); L and R
    carry the same interpolated sample. Pure, unit-tested.
    """
    import struct as _struct
    samples = _struct.unpack("<%dh" % (len(pcm960) // 2), pcm960)
    out = bytearray()
    for i in range(960):
        pos = i * 0.5
        idx = int(pos)
        frac = pos - idx
        s0 = samples[idx]
        s1 = samples[idx + 1] if idx + 1 < len(samples) else s0
        s = int(s0 + (s1 - s0) * frac)
        out += _struct.pack("<hh", s, s)
    return bytes(out)


def stream_tts_pcm_chunks(root, agent, sentence):
    """Stream one sentence's TTS as 24 kHz mono PCM chunks (v12).

    gemini-3.8-flash-lite-tts via streamGenerateContent?alt=sse,
    with the agent's exact designed voice ID. Measured offline:
    first PCM chunk 0.65 s, full sentence 1.07 s -- playback can
    start on the first chunk instead of waiting for a full WAV.
    Yields raw PCM bytes (not WAV); the caller upsamples to
    Discord frames. Falls back to flash-tts on 404 only.
    """
    import base64 as _b64
    from staff.voice import _gemini_api_key, load_profiles, PREBUILT_VOICES, _edge_tts_synthesize
    key = _gemini_api_key(root)
    if not key:
        raise RuntimeError("Gemini API key is not configured.")
    voice_id = load_profiles(root)[agent].get("gemini_voice_id") or ""
    if not voice_id:
        raise RuntimeError("No Gemini voice id for " + agent + ".")
    body = json.dumps({
        "contents": [{"parts": [{"text": sentence}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": voice_id}},
        },
    }).encode()
    last_error = None
    # Edge TTS is PRIMARY (Nov 13, James's call): free, no quota, distinct
    # per agent. Render the whole sentence, then yield it as 24 kHz PCM
    # chunks like Gemini. Gemini is the fallback if Edge ever fails.
    try:
        _edge = _edge_tts_synthesize(root, agent, sentence)
    except Exception:
        _edge = None
    if _edge is not None:
        _wav, _dur = _edge
        import io as _io2
        import wave as _wave2
        with _wave2.open(_io2.BytesIO(_wav)) as _clip:
            _frames = _clip.readframes(_clip.getnframes())
        _chunk_bytes = 960 * 2  # 20 ms at 24 kHz, 16-bit mono
        _total = 0
        for _i in range(0, len(_frames), _chunk_bytes):
            _piece = _frames[_i:_i + _chunk_bytes]
            _total += len(_piece)
            yield _piece
        _LAST_TTS_STREAM.update({"model": "edge-tts", "chunks": max(1, _total // _chunk_bytes), "pcm_bytes": _total, "finish": "edge"})
        return
    for model in ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"):
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":streamGenerateContent?alt=sse",
            data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST")
        resp = None
        for _attempt, _delay in ((0, 0.0), (1, 1.0), (2, 2.0), (3, 4.0)):
            if _delay:
                import time as _time
                _time.sleep(_delay)
            try:
                resp = urllib.request.urlopen(req, timeout=60)
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    # Transient rate limit: back off and retry the SAME
                    # model so the agent keeps its designed voice instead
                    # of falling through to the single-voice MeloTTS.
                    last_error = RuntimeError("Gemini TTS failed (HTTP 429).")
                    continue
                if e.code == 404:
                    last_error = RuntimeError("Gemini TTS model not found: " + model)
                    break
                raise
        if resp is None:
            continue
            raise RuntimeError("Gemini TTS failed (HTTP %s)." % e.code)
        chunks = 0
        pcm_total = 0
        finish = None
        try:
            with resp:
                for raw in resp:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload.startswith("{"):
                        continue
                    try:
                        obj = json.loads(payload)
                    except ValueError:
                        continue
                    cand = (obj.get("candidates") or [{}])[0]
                    if cand.get("finishReason"):
                        finish = cand["finishReason"]
                    parts = (cand.get("content") or {}).get("parts") or []
                    for part in parts:
                        blob = part.get("inlineData")
                        if blob and blob.get("data"):
                            pcm = _b64.b64decode(blob["data"])
                            chunks += 1
                            pcm_total += len(pcm)
                            yield pcm
        except urllib.error.HTTPError as e:
            raise RuntimeError("Gemini TTS failed (HTTP %s)." % e.code)
        _LAST_TTS_STREAM.update({"model": model, "chunks": chunks, "pcm_bytes": pcm_total, "finish": finish})
        return
    # 3.8 models exhausted (daily quota 100): try the 2.5 model with the
    # agent's prebuilt voice (own quota, verified working) before giving
    # up to MeloTTS.
    _prebuilt = PREBUILT_VOICES.get(agent)
    if _prebuilt:
        _pb_body = json.dumps({
            "contents": [{"parts": [{"text": sentence}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": _prebuilt}}},
            },
        }).encode()
        for _attempt, _delay in ((0, 0.0), (1, 1.0), (2, 2.0)):
            if _delay:
                import time as _time
                _time.sleep(_delay)
            _pb_req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:streamGenerateContent?alt=sse",
                data=_pb_body, headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST")
            try:
                _pb_resp = urllib.request.urlopen(_pb_req, timeout=60)
                break
            except urllib.error.HTTPError as _pb_e:
                # 429 = quota; 400 is often the transient "tried to
                # generate text" quirk -- retry both.
                if _pb_e.code in (400, 429):
                    _pb_resp = None
                    continue
                _pb_resp = None
                break
            except Exception:
                _pb_resp = None
                break
        if _pb_resp is not None:
            _chunks = 0
            _pcm_total = 0
            _finish = None
            try:
                for _raw in _pb_resp:
                    _line = _raw.decode("utf-8", "ignore").strip()
                    if not _line.startswith("data:"):
                        continue
                    _payload = _line[5:].strip()
                    if _payload == "[DONE]":
                        break
                    try:
                        _obj = json.loads(_payload)
                    except ValueError:
                        continue
                    _cands = _obj.get("candidates") or []
                    if _cands:
                        _finish = _cands[0].get("finishReason")
                    _parts = ((_cands[0].get("content") or {}) if _cands else {}).get("parts") or []
                    for _part in _parts:
                        _blob = _part.get("inlineData")
                        if _blob and _blob.get("data"):
                            _pcm = _b64.b64decode(_blob["data"])
                            _chunks += 1
                            _pcm_total += len(_pcm)
                            yield _pcm
            except urllib.error.HTTPError as e:
                raise RuntimeError("Gemini TTS failed (HTTP %s)." % e.code)
            _LAST_TTS_STREAM.update({"model": "gemini-2.5-flash-preview-tts", "chunks": _chunks, "pcm_bytes": _pcm_total, "finish": _finish})
            return
    # Edge TTS (Nov 13): free, no quota, distinct per agent. Render the
    # whole sentence, then yield it as 24 kHz PCM chunks like Gemini.
    try:
        _edge = _edge_tts_synthesize(root, agent, sentence)
    except Exception:
        _edge = None
    if _edge is not None:
        _wav, _dur = _edge
        import io as _io
        import wave as _wave
        with _wave.open(_io.BytesIO(_wav)) as _clip:
            _rate = _clip.getframerate()
            _frames = _clip.readframes(_clip.getnframes())
        # Edge renders at 24 kHz mono (matching Gemini's stream rate).
        _chunk_bytes = 960 * 2  # 20 ms at 24 kHz, 16-bit mono
        _total = 0
        for _i in range(0, len(_frames), _chunk_bytes):
            _piece = _frames[_i:_i + _chunk_bytes]
            _total += len(_piece)
            yield _piece
        _LAST_TTS_STREAM.update({"model": "edge-tts", "chunks": max(1, _total // _chunk_bytes), "pcm_bytes": _total, "finish": "edge"})
        return
    raise last_error or RuntimeError("Gemini TTS failed.")


# Voice topic routing (Nov 13): same keyword sets as the staff floor, so
# an unnamed turn goes to the agent whose department it belongs to.
_VOICE_TOPIC_KEYWORDS = {
    'Cameron': [r'\brefund\b', r'\bprivacy\b', r'\blegal\b',
                r'\bpolic(?:y|ies)\b', r'\bcontract\b', r'\bcompliance\b',
                r'\bhiring\b', r'\bemployee\b', r'\bhandbook\b',
                r'\breturn policy\b', r'\bshipping policy\b',
                r'\bterms of service\b', r'\bhr\b'],
    'Jordan': [r'\bwebsite\b', r'\bgithub\b', r'\bcloudflare\b',
               r'\bpreview\b', r'\bstorefront\b', r'\bcheckout\b',
               r'\bsquare\b', r'\bdomain\b', r'\bdeploy\b',
               r'\bcountdown\b', r'\brepo\b', r'\bcodebase\b',
               r'\bbug\b', r'\bsite\b'],
    'Avery': [r'\bdesign\b', r'\btumbler\b', r'\bwrap\b', r'\bmockup\b',
              r'\bvisual\b', r'\bcolou?rs?\b', r'\bart\b', r'\bartworks?\b',
              r'\bmarketing\b', r'\bphoto\b', r'\bpicture\b',
              r'\bgraphic\b', r'\bpng\b', r'\bjpg\b', r'\bimage\b'],
    'Morgan': [r'\blaunch\b', r'\boperations?\b', r'\bstatus\b',
               r'\bschedule\b', r'\bteam\b', r'\bmeeting\b',
               r'\bplan\b', r'\bprogress\b', r'\bupdate\b',
               r'\blooking\b', r'\beverything\b', r'\btrack\b',
               r'\bworking\b', r'\bwork\b'],
}


def _voice_topic_winner(text, agents_in_channel):
    scores = {}
    for agent, patterns in _VOICE_TOPIC_KEYWORDS.items():
        if agent not in agents_in_channel:
            continue
        hits = sum(1 for pattern in patterns if re.search(pattern, text, re.I))
        if hits:
            scores[agent] = hits
    if not scores:
        return None
    best = max(scores.values())
    winners = [agent for agent, score in scores.items() if score == best]
    return winners[0] if len(winners) == 1 else None


def decide_voice_answer(agents_in_channel, self_agent, transcript, last_agent):
    """Who answers a turn in a voice call (pure, unit-tested).

    Single agent: always answers. Multi-agent: a named agent
    answers only when named; an everyone/whole-team turn is
    answered by all (serialised by the floor lock in _answer,
    so they speak one after another, never over each other);
    an unnamed turn goes to the agent whose department the topic
    belongs to (design->Avery, site->Jordan, policy->Cameron,
    ops->Morgan); with no clear topic it goes to the agent who
    spoke last, else the first agent in canonical order
    (Morgan first).
    """
    if len(agents_in_channel) <= 1:
        return True
    text = (transcript or "").lower()
    named = [a for a in agents_in_channel if re.search(r"\b" + re.escape(a.lower()) + r"\b", text)]
    if named:
        return self_agent in named
    if re.search(r"\b(everyone|everybody|all of you|all agents|whole team|each of you)\b", text):
        return True
    topic = _voice_topic_winner(text, agents_in_channel)
    if topic:
        return self_agent == topic
    if last_agent and last_agent in agents_in_channel:
        return self_agent == last_agent
    return self_agent == agents_in_channel[0]


def _cascade_tts_wav(root, agent, sentence):
    """One cascade sentence as WAV, in the agent's old Gemini voice.

    Uses gemini-3.8-flash-lite-tts first (faster than Flash TTS, and
    designed voices work with both), falling back to
    gemini-3.8-flash-tts. Returns raw WAV bytes (24 kHz mono) so the
    caller can play them directly -- no Ogg conversion step, which
    was a per-sentence ffmpeg round trip in the old speak() path.
    Raises if both models fail, so the caller can fall back to
    speak() for that sentence.
    """
    import base64 as _b64
    import json as _json
    import urllib.error as _urlerr
    import urllib.request as _urlreq
    from staff.voice import _gemini_api_key, load_profiles
    key = _gemini_api_key(root)
    if not key:
        raise RuntimeError("Gemini API key is not configured.")
    voice_id = load_profiles(root)[agent].get("gemini_voice_id") or ""
    if not voice_id:
        raise RuntimeError("No Gemini voice id for " + agent + ".")
    body = _json.dumps({
        "contents": [{"parts": [{"text": sentence}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": voice_id}},
        },
    }).encode()
    last_error = None
    for model in ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"):
        req = _urlreq.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent",
            data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST")
        try:
            with _urlreq.urlopen(req, timeout=60) as resp:
                payload = _json.loads(resp.read())
        except _urlerr.HTTPError as e:
            if e.code == 404:
                last_error = RuntimeError("Gemini TTS model not found: " + model)
                continue
            raise RuntimeError("Gemini TTS failed (HTTP %s)." % e.code)
        parts = ((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        blob = next((p.get("inlineData") for p in parts if p.get("inlineData")), None)
        if not blob or not blob.get("data"):
            last_error = RuntimeError("Gemini TTS returned no audio.")
            continue
        wav = _b64.b64decode(blob["data"])
        if wav[:4] != b"RIFF":
            last_error = RuntimeError("Gemini TTS returned non-WAV audio.")
            continue
        return wav
    raise last_error or RuntimeError("Gemini TTS failed.")


def _queue_get_sentence(sentence_queue, stop_flag):
    """Blocking queue get that still exits promptly when stopped.

    Used in an executor thread so the asyncio loop never blocks.
    Returns None on stop or on a sentinel None from the producer.
    """
    while True:
        try:
            return sentence_queue.get(timeout=5)
        except queue.Empty:
            if stop_flag is not None and stop_flag.is_set():
                return None
            continue


class TurnTracker:
    """Turn-taking state machine over 16 kHz mono audio.

    Events returned by feed(): 'barge_in' (the user started speaking
    while the agent was playing, past the debounce) and 'turn_ended'
    (a completed turn with its PCM). A turn starts after a few
    consecutive speech frames and ends after ~500 ms of silence or
    after 60 seconds, whichever comes first. While the agent plays,
    the first half second is grace (speaker bleed, join noises), then
    a longer speech run than the idle threshold counts as a barge-in,
    so a cough does not cut the agent off.
    """

    def __init__(self, vad=None, vad_mode=2, start_frames=3, barge_frames=6,
                 silence_frames=25, max_seconds=60, grace_seconds=0.5):
        if vad is None:
            import webrtcvad
            vad = webrtcvad.Vad(vad_mode)
        self.vad = vad
        self.start_frames = start_frames
        self.barge_frames = barge_frames
        self.silence_frames = silence_frames
        self.max_bytes = max_seconds * 16000 * 2
        self.grace_seconds = grace_seconds
        self.pre_roll = deque(maxlen=25)  # ~500 ms of audio before a turn
        self.speech_frames_seen = 0
        self.last_feed_time = 0.0
        self.playing = False
        self.play_started = 0.0
        self.reset_turn()

    def reset_turn(self):
        self.state = "idle"
        self.speech = 0
        self.silence = 0
        self.turn_pcm = bytearray()
        self.barge_speech = 0
        self.barge_pcm = bytearray()
        self.barged = False

    def set_playing(self, playing, now=None):
        self.playing = playing
        self.play_started = now if now is not None else time.monotonic()
        self.barge_speech = 0
        self.barge_pcm = bytearray()
        self.barged = False
        if not playing:
            # Agent audio tail must not seed the next turn's pre-roll.
            self.pre_roll.clear()

    def feed(self, pcm16k, now=None, speaker_is_human=True):
        """Feed 16 kHz mono bytes; returns a list of (event, payload).

        speaker_is_human: only human speech can barge in. Another
        agent's speech while this agent is playing is ignored for
        barge purposes -- the agent finishes its sentence, and the
        peer's ongoing speech starts a new turn via the idle path.
        """
        now = now if now is not None else time.monotonic()
        self.last_feed_time = now
        events = []
        for offset in range(0, len(pcm16k) - FRAME_BYTES + 1, FRAME_BYTES):
            frame = pcm16k[offset:offset + FRAME_BYTES]
            speech = bool(self.vad.is_speech(frame, 16000))
            if speech:
                self.speech_frames_seen += 1
            self.pre_roll.append(frame)
            in_grace = self.playing and (now - self.play_started) < self.grace_seconds
            just_barged = False
            if self.playing and not in_grace and not self.barged and speaker_is_human:
                if speech:
                    self.barge_speech += 1
                    self.barge_pcm += frame
                    if self.barge_speech >= self.barge_frames:
                        self.barged = True
                        just_barged = True
                        events.append(("barge_in", None))
                        if self.state == "idle":
                            self.state = "speaking"
                            # No pre-roll here: during playback it may
                            # hold agent audio picked up by the mic.
                            self.turn_pcm = bytearray(self.barge_pcm)
                            self.speech = self.barge_speech
                            self.silence = 0
                else:
                    self.barge_speech = 0
                    self.barge_pcm = bytearray()
            if just_barged:
                # The barge frame is already in turn_pcm; do not count it twice.
                continue
            if self.state == "idle":
                if speech and not self.playing:
                    self.speech += 1
                    if self.speech == 1:
                        self.turn_pcm = bytearray(b"".join(self.pre_roll))
                    else:
                        self.turn_pcm += frame
                    if self.speech >= self.start_frames:
                        self.state = "speaking"
                        self.silence = 0
                elif not speech:
                    self.speech = 0
                    self.turn_pcm = bytearray()
            elif self.state == "speaking":
                self.turn_pcm += frame
                if speech:
                    self.silence = 0
                else:
                    self.silence += 1
                if self.silence >= self.silence_frames or len(self.turn_pcm) >= self.max_bytes:
                    truncated = len(self.turn_pcm) >= self.max_bytes
                    pcm = bytes(self.turn_pcm)
                    if self.silence:
                        pcm = pcm[:max(0, len(pcm) - self.silence * FRAME_BYTES)]
                    events.append(("turn_ended", (pcm, truncated)))
                    self.reset_turn()
        return events


    def tick(self, now=None):
        """End a speaking turn if no frames arrived for ~500 ms."""
        now = now if now is not None else time.monotonic()
        if self.state != "speaking":
            return []
        if now - self.last_feed_time < 0.5:
            return []
        pcm = bytes(self.turn_pcm)
        self.reset_turn()
        return [("turn_ended", (pcm, False))]


def pcm_to_wav(pcm16k):
    """Wrap raw 16 kHz mono s16le PCM in a WAV header for transcribe()."""
    import io
    import wave
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(pcm16k)
    return buffer.getvalue()


def resample_pcm48_to_16k_wav(pcm48):
    """48 kHz stereo s16le -> 16 kHz mono WAV via ffmpeg.

    Proper low-pass resampling, unlike the naive decimation used for
    VAD. Returns WAV bytes, or None if ffmpeg is missing / fails.
    """
    try:
        import subprocess
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "s16le", "-ar", "48000",
             "-ac", "2", "-i", "-", "-ar", "16000", "-ac", "1",
             "-f", "s16le", "-"],
            input=pcm48, capture_output=True, timeout=30)
        if proc.returncode == 0 and proc.stdout:
            # Wrap as WAV here: ffmpeg WAV-to-pipe leaves a
            # placeholder frame count in the header.
            return pcm_to_wav(proc.stdout)
    except Exception:
        pass
    return None


def slice_raw_for_turn(raw_buffer, turn_pcm_len):
    """Raw 48 kHz stereo bytes matching a 16 kHz mono turn.

    Each fed 20 ms packet is 3840 raw bytes -> 640 downmixed bytes,
    so a turn of N mono bytes corresponds to the last 6*N raw bytes.
    Returns None when the buffer does not hold the full turn.
    """
    need = turn_pcm_len * 6
    if need <= 0 or len(raw_buffer) < need:
        return None
    return bytes(raw_buffer[-need:])


class VoiceSession:
    """One agent in one voice channel, owned by the supervisor loop."""

    def __init__(self, supervisor, agent, guild_id, channel_id, text_channel):
        self.supervisor = supervisor
        self.root = supervisor.root
        self.chat = supervisor.chat
        self.agent = agent
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.text_channel = text_channel
        self.loop = supervisor.loop
        self.tracker = TurnTracker()
        self.audio_queue = queue.Queue()
        self.closed = threading.Event()
        self.client = None
        self._client_task = None
        self.vc = None
        self.channel = None
        self.human_ids = set()
        self.peer_agent_ids = set()
        # Humans already greeted in this call (Nov 13, 2026): an agent who
        # joins to call a human greets an empty room, because the human
        # arrives after the join greeting. When the human then joins,
        # _on_voice_state_update greets them by name, once per human.
        self._greeted_humans = set()
        # Meeting conductor state (Nov 13): set by the supervisor when
        # this agent joins as a meeting leader.
        self.meeting_topic = None
        self.meeting_agents = []
        self.meeting_updated = set()
        # Presentation state (Nov 13): {'title', 'slides', 'index'} while
        # this agent is presenting a deck in the call.
        self.presentation = None
        self.tool_requests = []
        self.autonomous = False
        self.autonomous_started_at = None
        self.generation_task = None
        self.interrupted = False
        self.busy = False
        self.packet_count = 0
        self._logged_empty_pcm = False
        self._raw_buffer = bytearray()
        self._raw_buffer_cap = 12000000  # ~62 s of 48 kHz stereo
        # Gemini Live bridge (v10): None until start_live() succeeds.
        # While live_active, _consume_audio streams packets to Live
        # instead of running the turn tracker, and playback is the
        # live source (silence when idle), not per-turn TTS files.
        self.live = None
        self.live_active = False
        self.live_playback = None
        self.live_source = None
        # Live input recording (diagnostic): the exact 16 kHz mono
        # bytes streamed to Live, capped at 60 s, saved on leave so a
        # "Live heard nothing" call can be transcribed offline and
        # separated from "Live heard garbage".
        self._live_buffer = bytearray()
        self._live_buffer_cap = 1920000

    def _vc_state(self):
        try:
            return {'connected': bool(self.vc.is_connected()), 'listening': bool(self.vc.is_listening())}
        except Exception:
            return {}

    def _debug(self, kind, data=None):
        # Best-effort diagnostic log for live voice-call debugging.
        # This file is in work/ (bind-mounted), so it survives restarts
        # and can be read without touching the running session.
        try:
            record = {'time': time.time(), 'agent': self.agent, 'kind': kind}
            if data:
                record.update(data)
            path = self.root / 'work' / 'discord-call-debug.jsonl'
            with path.open('a') as handle:
                handle.write(json.dumps(record) + '\n')
        except Exception:
            pass

    def log(self, kind, text, provider=None):
        try:
            from staff.voice import log_voice_send
            log_voice_send(self.root, self.agent, kind, str(self.channel_id), text, provider=provider)
        except Exception:
            pass

    def _post_text(self, text):
        token = self.supervisor.token(self.agent)
        if not token or not self.text_channel:
            return
        if not _discord_post_message(token, self.text_channel, text):
            self._debug('post_text_failed', {'channel': str(self.text_channel), 'error': 'Discord post failed'})

    def _post_text_chunked(self, text):
        """Post a long result (e.g. a slide-deck answer with a link)
        as sequential Discord messages while the call is still live.
        Returns how many chunks posted."""
        posted = 0
        for chunk in _split_discord_chunks(text):
            token = self.supervisor.token(self.agent)
            if _discord_post_message(token, self.text_channel, chunk):
                posted += 1
            else:
                self._debug('post_text_failed', {'channel': str(self.text_channel), 'error': 'Discord post failed'})
                break
        return posted


    def _post_file(self, path, caption=''):
        """Post a file to the call's text channel (multipart, like the
        bridge). Returns True on success, False otherwise."""
        import json as _json
        from pathlib import Path as _Path
        token = None
        try:
            token = self.supervisor.token(self.agent)
        except Exception:
            token = None
        if not token:
            try:
                token = self.supervisor.bridge.token(self.agent)
            except Exception:
                token = None
        if not token or not self.text_channel:
            return False
        try:
            import requests as _requests
            p = _Path(path)
            if not p.exists():
                return False
            with p.open('rb') as stream:
                resp = _requests.post(
                    "https://discord.com/api/v10/channels/" + str(self.text_channel) + "/messages",
                    headers={"Authorization": "Bot " + token, "User-Agent": "OnyxAndInkStaff/1.0"},
                    files={'files[0]': (p.name, stream)},
                    data={'payload_json': _json.dumps({'content': (caption or ('shared a file: ' + p.name))[:2000], 'allowed_mentions': {'parse': []}})},
                    timeout=35)
            return resp.status_code in (200, 201)
        except Exception:
            return False

    def share_file(self, path, caption=''):
        """Share one file to the call's text channel. Logs voice_share."""
        from pathlib import Path as _Path
        ok = self._post_file(path, caption or ('shared a file: ' + _Path(path).name))
        self._debug('voice_share', {'file': _Path(path).name, 'ok': ok})
        return ok

    def start_presentation(self, title, slide_paths):
        """Begin presenting a deck: post slide 1 and track the index."""
        from pathlib import Path as _Path
        slides = [str(s) for s in (slide_paths or [])]
        if not slides:
            return None
        self.presentation = {'title': title or 'Presentation', 'slides': slides, 'index': 0}
        self.show_slide(0)
        return (1, len(slides))

    def show_slide(self, index):
        """Post the slide at `index` (0-based) and update the position."""
        from pathlib import Path as _Path
        pres = getattr(self, 'presentation', None)
        if not pres or not pres.get('slides'):
            return None
        idx = max(0, min(int(index), len(pres['slides']) - 1))
        pres['index'] = idx
        path = pres['slides'][idx]
        caption = 'Slide %d of %d: %s' % (idx + 1, len(pres['slides']), pres.get('title') or '')
        self._post_file(path, caption)
        self._debug('voice_slide', {'slide': idx + 1, 'of': len(pres['slides']), 'file': _Path(path).name})
        return (idx + 1, len(pres['slides']))

    def next_slide(self):
        """Advance one slide; returns (n, total) or None at the end."""
        pres = getattr(self, 'presentation', None)
        if not pres or not pres.get('slides'):
            return None
        if pres['index'] + 1 >= len(pres['slides']):
            return None
        return self.show_slide(pres['index'] + 1)

    def prev_slide(self):
        """Go back one slide; returns (n, total) or None at the start."""
        pres = getattr(self, 'presentation', None)
        if not pres or not pres.get('slides'):
            return None
        if pres['index'] <= 0:
            return None
        return self.show_slide(pres['index'] - 1)

    async def start(self):
        import discord
        from discord import opus
        from discord.ext import voice_recv
        if not opus.is_loaded():
            opus.load_opus("libopus.so.0")
        # Silence-frame fix (v5) + DAVE receive fix (v10.4): Discord
        # sends 3-byte OPUS_SILENCE frames (b'\xf8\xff\xfe') when a
        # speaker pauses / joins. voice_recv only skips those for
        # UNKNOWN speakers; for a known speaker it feeds them to the
        # Opus decoder, which raises OpusError "corrupted stream",
        # kills the packet router thread, and stops listening for
        # the whole call. Patch the decoder once so silence (and any
        # corrupt frame) becomes silence PCM instead of a fatal
        # error. v10.4 adds the DAVE layer on top: since March 2026
        # every Discord voice call outside Stage channels is DAVE
        # end-to-end encrypted by default, and voice_recv's reader
        # never DAVE-decrypts -- it decodes DAVE ciphertext as Opus,
        # which is why live-call audio was loud but unintelligible
        # in every engine while send and voice messages worked.
        # The bot's own discord.py client already negotiates a DAVE
        # session (davey) for sending; here we reuse that session's
        # decrypt() for incoming packets, before Opus decode, and
        # fall back to the raw bytes if DAVE is off or decrypt
        # fails, so non-DAVE behaviour is unchanged.
        # MLS message diagnostic (Nov 13): log every binary frame on the
        # voice WebSocket so we can see whether Discord sends the
        # Welcome/Commit/Proposals messages that advance the DAVE epoch.
        try:
            from discord.gateway import DiscordVoiceWebSocket as _DVS
            if not getattr(_DVS, '_onyx_mls_logged', False):
                _orig_rbm = _DVS.received_binary_message

                async def _logged_rbm(self, msg):
                    import json as _json
                    import time as _time
                    _op = msg[2] if len(msg) > 2 else None
                    _names = {25: 'MLS_EXTERNAL_SENDER', 26: 'MLS_KEY_PACKAGE', 27: 'MLS_PROPOSALS', 28: 'MLS_COMMIT_WELCOME', 29: 'MLS_ANNOUNCE_COMMIT_TRANSITION', 30: 'MLS_WELCOME', 31: 'MLS_INVALID_COMMIT_WELCOME'}
                    _rec = {'time': _time.time(), 'agent': 'Morgan', 'kind': 'mls_msg', 'op': _op, 'op_name': _names.get(_op, 'unknown'), 'len': len(msg)}
                    try:
                        with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                            _f.write(_json.dumps(_rec) + '\n')
                    except Exception:
                        pass
                    _result = await _orig_rbm(self, msg)
                    # DAVE FIX (Nov 13): discord.py never calls
                    # prepare_transition on the session, so the new keys are
                    # never adopted and `ready` stays False. Call it here
                    # after a Welcome / Commit is processed.
                    try:
                        if _op in (29, 30):
                            import struct as _struct
                            _tid = _struct.unpack_from('>H', msg, 3)[0]
                            _conn2 = getattr(self, '_connection', None)
                            _sess2 = getattr(_conn2, 'dave_session', None) if _conn2 else None
                            if _sess2 is not None:
                                _pv = getattr(_conn2, 'dave_protocol_version', 1)
                                _sess2.prepare_transition(_tid, _pv)
                                import json as _json2
                                with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                                    _f.write(_json2.dumps({'time': __import__('time').time(), 'agent': 'Morgan', 'kind': 'dave_prepare_transition', 'transition_id': _tid, 'protocol_version': _pv}) + '\n')
                    except Exception as _e:
                        try:
                            import json as _json3
                            with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                                _f.write(_json3.dumps({'time': __import__('time').time(), 'agent': 'Morgan', 'kind': 'dave_prepare_transition_failed', 'error': str(_e)[:200]}) + '\n')
                        except Exception:
                            pass
                    # After processing, log the DAVE session state so we can
                    # see whether this message advanced the epoch / ready.
                    try:
                        _conn = getattr(self, '_connection', None)
                        _sess = getattr(_conn, 'dave_session', None) if _conn else None
                        _after = {'time': _time.time(), 'agent': 'Morgan', 'kind': 'mls_after', 'op': _op, 'op_name': _names.get(_op, 'unknown')}
                        if _sess is not None:
                            try:
                                _after['dave_ready'] = _sess.ready
                            except Exception:
                                _after['dave_ready'] = None
                            try:
                                _after['dave_epoch'] = _sess.epoch
                            except Exception:
                                _after['dave_epoch'] = None
                            try:
                                _after['dave_users'] = [str(u) for u in (_sess.get_user_ids() or [])]
                            except Exception:
                                _after['dave_users'] = None
                            try:
                                _after['dave_status'] = str(_sess.status)
                            except Exception:
                                _after['dave_status'] = None
                        else:
                            _after['dave_session'] = None
                        with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                            _f.write(_json.dumps(_after) + '\n')
                    except Exception:
                        pass
                    return _result

                _DVS.received_binary_message = _logged_rbm
                _DVS._onyx_mls_logged = True
                self._debug('mls_logging_on', {'note': 'voice websocket MLS frames will be logged'})
        except Exception as error:
            self._debug('mls_logging_failed', {'error': str(error)[:120]})
        # DAVE FIX (Nov 13): the session reaches epoch 1 with the group
        # formed, but `ready` stays False, so discord.py sends plaintext
        # Opus that a DAVE client cannot play (Morgan sounds mute).
        # Override can_encrypt to trust the epoch + group membership
        # instead of the `ready` flag.
        try:
            from discord.voice_state import VoiceConnectionState as _VCS
            if not getattr(_VCS, '_onyx_can_enc_fix', False):
                _orig_can_enc = _VCS.can_encrypt.fget

                def _fixed_can_encrypt(self):
                    try:
                        _sess = getattr(self, 'dave_session', None)
                        if _sess is None:
                            return False
                        if getattr(self, 'dave_protocol_version', 0) == 0:
                            return False
                        # Trust a real epoch + a multi-member group.
                        try:
                            _epoch = _sess.epoch
                        except Exception:
                            _epoch = None
                        if _epoch is not None and _epoch >= 1:
                            return True
                        try:
                            _uids = _sess.get_user_ids() or []
                        except Exception:
                            _uids = []
                        if len(_uids) >= 2:
                            return True
                        return _orig_can_enc(self)
                    except Exception:
                        return False

                _VCS.can_encrypt = property(_fixed_can_encrypt)
                _VCS._onyx_can_enc_fix = True
                self._debug('dave_can_enc_fix', {'note': 'can_encrypt now trusts epoch>=1 / group>=2'})
        except Exception as error:
            self._debug('dave_can_enc_fix_failed', {'error': str(error)[:120]})
        # DAVE FIX (Nov 13): wrap encrypt_opus so a failure falls back to
        # plaintext instead of killing the whole audio send (which drops
        # even the green speaking outline).
        try:
            import davey as _davey
            if not getattr(_davey.DaveSession, '_onyx_enc_wrap', False):
                _orig_encrypt_opus = _davey.DaveSession.encrypt_opus

                def _safe_encrypt_opus(self, data):
                    try:
                        return _orig_encrypt_opus(self, data)
                    except Exception as error:
                        try:
                            import json as _json
                            with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                                _f.write(_json.dumps({'time': __import__('time').time(), 'agent': 'Morgan', 'kind': 'encrypt_opus_failed', 'error': str(error)[:200]}) + '\n')
                        except Exception:
                            pass
                        return data

                _davey.DaveSession.encrypt_opus = _safe_encrypt_opus
                _davey.DaveSession._onyx_enc_wrap = True
                self._debug('dave_encrypt_wrap', {'note': 'encrypt_opus falls back to plaintext on failure'})
        except Exception as error:
            self._debug('dave_encrypt_wrap_failed', {'error': str(error)[:120]})
        # DAVE FIX (Nov 13, part 2): discord.py's _execute_transition never
        # signals the davey session, so the prepared keys are never switched
        # in. Wrap it to call dave_session.execute_transition.
        try:
            from discord.voice_state import VoiceConnectionState as _VCS2
            if not getattr(_VCS2, '_onyx_exec_trans_fix', False):
                _orig_exec_trans = _VCS2._execute_transition

                async def _fixed_exec_trans(self, transition_id):
                    _res = await _orig_exec_trans(self, transition_id)
                    try:
                        _sess3 = getattr(self, 'dave_session', None)
                        if _sess3 is not None:
                            _ok = _sess3.execute_transition(transition_id)
                            import json as _json4
                            with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                                _f.write(_json4.dumps({'time': __import__('time').time(), 'agent': 'Morgan', 'kind': 'dave_execute_transition', 'transition_id': transition_id, 'executed': bool(_ok), 'ready': bool(_sess3.ready)}) + '\n')
                    except Exception as _e2:
                        try:
                            import json as _json5
                            with open('/app/work/discord-call-debug.jsonl', 'a') as _f:
                                _f.write(_json5.dumps({'time': __import__('time').time(), 'agent': 'Morgan', 'kind': 'dave_execute_transition_failed', 'error': str(_e2)[:200]}) + '\n')
                        except Exception:
                            pass
                    return _res

                _VCS2._execute_transition = _fixed_exec_trans
                _VCS2._onyx_exec_trans_fix = True
                self._debug('dave_exec_trans_fix', {'note': '_execute_transition now signals the davey session'})
        except Exception as error:
            self._debug('dave_exec_trans_fix_failed', {'error': str(error)[:120]})
        try:
            from discord.ext.voice_recv.router import PacketDecoder as _PD
            from discord.ext.voice_recv.rtp import OPUS_SILENCE as _SIL
            from discord.ext.voice_recv.silence import SILENCE_PCM as _SPCM
            _dave_debug = self._debug
            if not getattr(_PD, '_onyx_silence_patched', False):
                _orig_decode = _PD._decode_packet
                def _safe_decode(self, packet, _orig=_orig_decode, _dbg=_dave_debug):
                    try:
                        data = getattr(packet, 'decrypted_data', None)
                        if data is not None and data != _SIL:
                            try:
                                vc = self.sink.voice_client
                                conn = getattr(vc, '_connection', None) if vc else None
                                sess = getattr(conn, 'dave_session', None) if conn else None
                                proto = getattr(conn, 'dave_protocol_version', 0) if conn else 0
                                # DAVE fix (Nov 13): do NOT gate on sess.ready.
                                # `ready` reports whether the bot itself can
                                # encrypt (its own MLS exchange), not whether
                                # an incoming packet can be decrypted. Gating
                                # on it skipped decrypt for every packet while
                                # the session was still warming up, so DAVE
                                # ciphertext was decoded as raw Opus (garbage).
                                # Attempt decrypt whenever a session exists.
                                if sess is not None and proto:
                                    uid = getattr(self, '_cached_id', None)
                                    if not uid and vc is not None:
                                        try:
                                            uid = vc._get_id_from_ssrc(self.ssrc)
                                        except Exception:
                                            uid = None
                                        if uid:
                                            self._cached_id = uid
                                    if uid:
                                        import davey as _davey
                                        try:
                                            dec = sess.decrypt(uid, _davey.MediaType.audio, data)
                                        except Exception as derr:
                                            # Plaintext Opus (sender not using
                                            # DAVE) is NOT a failure: the data
                                            # is already usable. Log once and
                                            # fall through to Opus decode.
                                            if 'UnencryptedWhenPassthroughDisabled' in str(derr):
                                                if not getattr(self, '_dave_plain_logged', False):
                                                    self._dave_plain_logged = True
                                                    _dbg('dave_passthrough', {'user_id': uid})
                                            else:
                                                if not getattr(self, '_dave_fail_logged', False):
                                                    self._dave_fail_logged = True
                                                    _dbg('dave_decrypt_failed', {'error': str(derr)[:120]})
                                            dec = None
                                        if dec:
                                            packet.decrypted_data = dec
                                            data = dec
                                            if not getattr(self, '_dave_ok_logged', False):
                                                self._dave_ok_logged = True
                                                _dbg('dave_decrypt_ok', {'user_id': uid})
                            except Exception:
                                # DAVE lookup/decrypt setup failed; fall
                                # through to plain Opus decode below.
                                pass
                        if packet is not None and getattr(packet, 'decrypted_data', None) == _SIL:
                            return packet, _SPCM
                        return _orig(self, packet)
                    except Exception:
                        return packet, _SPCM
                _PD._decode_packet = _safe_decode
                _PD._onyx_silence_patched = True
        except Exception as error:
            self._debug('silence_patch_failed', {'error': str(error)[:120]})
        intents = discord.Intents(guilds=True, voice_states=True)
        session_self = self

        class _SessionClient(discord.Client):
            async def on_voice_state_update(self, member, before, after):
                await session_self._on_voice_state_update(member, before, after)

        self.client = _SessionClient(intents=intents)
        token = self.supervisor.token(self.agent)
        # login() first: wait_until_ready() raises until the client has
        # been initialised, so it cannot be called while start() still
        # runs in the background. Split start() into an awaited login
        # and a backgrounded gateway loop instead.
        await self.client.login(token)
        self._client_task = asyncio.create_task(self.client.connect())
        await self.client.wait_until_ready()
        channel = self.client.get_channel(int(self.channel_id))
        if channel is None:
            channel = await self.client.fetch_channel(int(self.channel_id))
        self.channel = channel
        self.vc = await channel.connect(cls=voice_recv.VoiceRecvClient)
        self.vc.listen(voice_recv.BasicSink(self._on_voice_packet))
        # DAVE diagnostic: discord.py itself supports DAVE (davey) on
        # the SEND path, but voice_recv's reader only decrypts the old
        # xsalsa20 modes and never DAVE-decrypts. If this channel is
        # DAVE-encrypted, every received packet decodes to garbage --
        # which would explain the entire history (send works, voice
        # messages work, live-call audio never transcribes). Log the
        # negotiated protocol version at join, not after the fact.
        try:
            _conn = getattr(self.vc, "_connection", None)
            _dave = getattr(_conn, "dave_session", None) if _conn else None
            _can = getattr(_conn, "can_encrypt", None) if _conn else None
            if callable(_can):
                _can = _can()
            self._debug('voice_crypto', {
                'mode': str(getattr(self.vc, "mode", "")),
                'dave_protocol_version': getattr(_conn, "dave_protocol_version", None) if _conn else None,
                'dave_session': bool(_dave),
                'dave_ready': getattr(_dave, "ready", None) if _dave else None,
                'can_encrypt': bool(_can) if _can is not None else None,
                'voice_endpoint': getattr(_conn, "endpoint", None) if _conn else None,
                'voice_endpoint_ip': getattr(_conn, "endpoint_ip", None) if _conn else None,
                'voice_port': getattr(_conn, "voice_port", None) if _conn else None,
                'voice_ip': getattr(_conn, "ip", None) if _conn else None,
            })
        except Exception as error:
            self._debug('voice_crypto_failed', {'error': str(error)[:120]})
        # DAVE race fix (Nov 13): wait for the session to become ready
        # before any audio, so encrypt_opus does not race the handshake.
        try:
            _conn = getattr(self.vc, '_connection', None) if self.vc else None
            _sess = getattr(_conn, 'dave_session', None) if _conn else None
            _waited = 0.0
            while _sess is not None and not getattr(_sess, 'ready', False) and _waited < 10.0:
                await asyncio.sleep(0.5)
                _waited += 0.5
                _conn = getattr(self.vc, '_connection', None) if self.vc else None
                _sess = getattr(_conn, 'dave_session', None) if _conn else None
            self._debug('dave_ready_wait', {'waited_s': _waited, 'ready': bool(_sess.ready) if _sess is not None else None, 'epoch': getattr(_sess, 'epoch', None) if _sess is not None else None})
        except Exception as error:
            self._debug('dave_ready_wait_failed', {'error': str(error)[:120]})
        self._reader_ref = getattr(self.vc, '_reader', None)
        try:
            import logging as _logging
            _logging.getLogger('discord.ext.voice_recv').setLevel(_logging.DEBUG)
        except Exception:
            pass
        # Raw UDP listener (diagnostics v3): fires on every raw voice
        # packet before SSRC mapping / decoding, so a silent sink can
        # be separated from "no UDP arrived at all".
        self._raw_count = 0
        def _raw_udp(data):
            try:
                self._raw_count += 1
                if self._raw_count == 1 or self._raw_count % 500 == 0:
                    ssrc = int.from_bytes(data[8:12], 'big') if len(data) >= 12 else -1
                    self._debug('raw_udp', {'count': self._raw_count, 'len': len(data), 'ssrc': ssrc})
            except Exception:
                pass
        try:
            self.vc._connection.add_socket_listener(_raw_udp)
        except Exception as error:
            self._debug('raw_listener_failed', {'error': str(error)[:120]})
        self._debug('listen_started', self._vc_state())
        # human_ids fix: voice_state.member can be None even for a
        # human already in the channel, so use the dict keys directly
        # (excluding only the bot itself).
        self_id = getattr(getattr(self.client, 'user', None), 'id', None)
        for member_id, voice_state in list(getattr(channel, "voice_states", {}).items()):
            if member_id == self_id:
                continue
            member = getattr(voice_state, "member", None)
            if member is not None and getattr(member, "bot", False):
                # v13: other staff bots are peers, not humans -- they
                # can speak and be answered, they just do not count
                # as a human in the channel.
                if str(member_id) in STAFF_BOT_IDS:
                    self.peer_agent_ids.add(member_id)
                continue
            self.human_ids.add(member_id)
        self.consumer = threading.Thread(target=self._consume_audio, daemon=True)
        self.consumer.start()

    def _on_voice_packet(self, user, data):
        """Receive sink callback: queue and return, never block."""
        # Log the FIRST callback even if pcm is empty: that distinguishes
        # "no packets arrived" from "packets arrived but decoded empty".
        if user is None:
            self._debug('packet_no_user', {})
            return
        if getattr(user, "bot", False):
            # v13: staff bots are speakers now; every other bot, and
            # our own bot, is still ignored.
            if str(getattr(user, "id", "")) not in STAFF_BOT_IDS:
                return
            if str(getattr(user, "id", "")) == str(getattr(getattr(self.client, "user", None), "id", None)):
                return
        pcm = getattr(data, "pcm", None)
        try:
            opus_len = len(getattr(data, 'opus', None) or b'')
        except Exception:
            opus_len = -1
        if not pcm:
            if not getattr(self, '_logged_empty_pcm', False):
                self._logged_empty_pcm = True
                self._debug('packet_empty_pcm', {'user': str(user.id), 'opus_len': opus_len})
            return
        self.packet_count += 1
        if self.packet_count == 1 or self.packet_count % 500 == 0:
            self._debug('packet', {'user': str(user.id), 'pcm_len': len(pcm), 'opus_len': opus_len, 'packet_count': self.packet_count})
        self.audio_queue.put((user.id, pcm))

    def _consume_audio(self):
        turn_speaker = ''
        while not self.closed.is_set():
            try:
                user_id, pcm48 = self.audio_queue.get(timeout=0.2)
            except queue.Empty:
                self._tick_count = getattr(self, '_tick_count', 0) + 1
                if self._tick_count % 25 == 0:
                    try:
                        reader = getattr(self, '_reader_ref', None)
                        # DAVE key-exchange diagnostic (Nov 13): log the
                        # MLS group membership and readiness each tick, so
                        # we can see whether James ever joins the group.
                        _dave_info = {}
                        try:
                            _conn = getattr(self.vc, '_connection', None) if self.vc else None
                            _sess = getattr(_conn, 'dave_session', None) if _conn else None
                            if _sess is not None:
                                try:
                                    _uids = _sess.get_user_ids()
                                except Exception:
                                    _uids = None
                                try:
                                    _epoch = _sess.epoch
                                except Exception:
                                    _epoch = None
                                try:
                                    _leaf = _sess.own_leaf_index
                                except Exception:
                                    _leaf = None
                                try:
                                    _can_enc = _sess.can_encrypt
                                except Exception:
                                    _can_enc = None
                                try:
                                    _can_pass = _sess.can_passthrough
                                except Exception:
                                    _can_pass = None
                                _dave_info = {
                                    'dave_proto': getattr(_conn, 'dave_protocol_version', None),
                                    'dave_ready': getattr(_sess, 'ready', None),
                                    'dave_users': [str(u) for u in (_uids or [])],
                                    'dave_status': str(getattr(_sess, 'status', None)),
                                    'dave_epoch': _epoch,
                                    'dave_leaf': _leaf,
                                    'dave_can_enc': _can_enc,
                                    'dave_can_pass': _can_pass,
                                }
                        except Exception:
                            pass
                        self._debug('reader_state', {**self._vc_state(), 'ssrc_map': {str(k): str(v) for k, v in getattr(self.vc, '_ssrc_to_id', {}).items()}, 'reader_error': str(getattr(reader, 'error', None))[:180] if reader else 'no_reader', **_dave_info})
                    except Exception:
                        pass
                # Auto-relisten (diagnostics v4): listening flips to
                # False during/after the greeting for an unknown
                # library reason. Restoring it here keeps the call
                # usable, and the flip log captures the reader error.
                try:
                    if self.vc is not None and not self.vc.is_listening() and getattr(self, '_relisten_count', 0) < 5:
                        reader = getattr(self, '_reader_ref', None)
                        self._debug('listening_stopped', {'reader_error': str(getattr(reader, 'error', None))[:180] if reader else 'no_reader'})
                        self._relisten_count = getattr(self, '_relisten_count', 0) + 1
                        import discord as _discord
                        from discord.ext import voice_recv as _vr
                        self.vc.listen(_vr.BasicSink(self._on_voice_packet))
                        self._reader_ref = getattr(self.vc, '_reader', None)
                        self._debug('relisten_ok', self._vc_state())
                except Exception as error:
                    if not getattr(self, '_relisten_failed', False):
                        self._relisten_failed = True
                        self._debug('relisten_failed', {'error': str(error)[:180]})
                # Live mode: the server's own VAD owns turn-taking,
                # so the local tracker must not fire turn events here.
                if self.live_active:
                    continue
                for event, payload in self.tracker.tick():
                    if event == "turn_ended":
                        pcm, truncated = payload
                        self._debug('turn_ended_timeout', {'pcm_len': len(pcm), 'speech_frames': self.tracker.speech_frames_seen})
                        self.loop.call_soon_threadsafe(self._on_turn, pcm, truncated, turn_speaker, slice_raw_for_turn(self._raw_buffer, len(pcm)))
                        turn_speaker = ''
                continue
            try:
                if not turn_speaker:
                    turn_speaker = str(user_id)
                pcm16k = downmix_pcm48_stereo_to_16k_mono(pcm48)
                if self.live_active and self.live is not None:
                    # Live mode: stream straight to Gemini, no turns.
                    # Also record the exact bytes Live receives.
                    self._live_buffer += pcm16k
                    if len(self._live_buffer) > self._live_buffer_cap:
                        del self._live_buffer[:len(self._live_buffer) - self._live_buffer_cap]
                    self.loop.call_soon_threadsafe(
                        self.live.send_audio_nowait, pcm16k)
                    continue
                self._raw_buffer += pcm48
                if len(self._raw_buffer) > self._raw_buffer_cap:
                    del self._raw_buffer[:len(self._raw_buffer) - self._raw_buffer_cap]
                _is_human_speaker = str(user_id) not in STAFF_BOT_IDS
                for event, payload in self.tracker.feed(pcm16k, speaker_is_human=_is_human_speaker):
                    if event == "barge_in":
                        self._debug('barge_in', {'speech_frames': self.tracker.speech_frames_seen})
                        self.loop.call_soon_threadsafe(self._on_barge)
                    elif event == "turn_ended":
                        pcm, truncated = payload
                        self._debug('turn_ended', {'pcm_len': len(pcm), 'truncated': truncated, 'speech_frames': self.tracker.speech_frames_seen})
                        self.loop.call_soon_threadsafe(self._on_turn, pcm, truncated, turn_speaker, slice_raw_for_turn(self._raw_buffer, len(pcm)))
                        turn_speaker = ''
            except Exception as error:
                # A consumer crash used to kill turn detection silently
                # for the rest of the call, with no log and no error
                # file. Log it, tell the user, and keep consuming.
                self._debug('consumer_error', {'error': str(error)[:180]})
                self._post_text("My listening loop hit an error just now. Say it again and I will keep listening.")
                continue

    def _on_barge(self):
        """User spoke over the agent: go silent now, answer later."""
        if self.closed.is_set():
            return
        if self.live_active:
            # Live mode: Gemini's server VAD already cut its own
            # reply and sent interrupted (queue cleared there). The
            # local tracker is not running, so there is nothing here
            # to cancel or stop.
            return
        if self.busy:
            self.interrupted = True
            if self.generation_task is not None and not self.generation_task.done():
                self.generation_task.cancel()
            if self.vc is not None and self.vc.is_playing():
                self.vc.stop_playing()
            self.tracker.set_playing(False)

    def _on_turn(self, pcm, truncated, speaker_id='', raw_pcm48=None):
        if self.closed.is_set():
            return
        if self.busy:
            # A finished turn while the agent was talking is itself
            # an interruption: drop the old reply, answer this one.
            self._on_barge()
            interrupted = True
        else:
            interrupted = self.interrupted
        self.interrupted = False
        self.generation_task = asyncio.ensure_future(self._answer(pcm, truncated, interrupted, speaker_id, raw_pcm48))

    async def _speak_tool_summary(self, summary):
        """Speak a finished tool result, only if the agent is idle.

        Called from a background tool callback, not from _answer,
        so it never cancels tool work and tool work never cancels
        it. If the agent is busy, the text post is the delivery
        and no summary is spoken over the live conversation.
        A barge-in during the summary stops its audio via
        vc.stop_playing(), exactly like any other playback.
        """
        if self.closed.is_set() or self.busy or self.vc is None:
            return
        self.busy = True
        try:
            # Speak the summary under the floor lock so it cannot cut
            # across another agent's turn in a multi-agent call.
            _flock = self.supervisor.voice_floor_lock(self.channel_id)
            async with _flock:
                frames, err = await self._play_pcm_stream(
                    stream_tts_pcm_chunks(self.root, self.agent, summary))
                if frames == 0 and err is not None:
                    raise err
        except Exception:
            try:
                from staff.voice import speak as _speak
                spoken = await self.loop.run_in_executor(
                    None, lambda: _speak(self.root, self.agent, summary))
                _flock2 = self.supervisor.voice_floor_lock(self.channel_id)
                async with _flock2:
                    await self._play(spoken["data"])
            except Exception:
                pass
        finally:
            self.busy = False

    async def _answer(self, pcm, truncated, interrupted, speaker_id='', raw_pcm48=None):
        self.busy = True
        _floor_lock = None
        try:
            from staff.voice import speak, transcribe
            try:
                wav_bytes = pcm_to_wav(pcm)
                # Turn-audio capture (v6): save the exact WAV sent to
                # Whisper so a wrong transcript can be checked against
                # the real audio (level, silence, duration).
                try:
                    import struct as _struct
                    samples = _struct.unpack('<%dh' % (len(pcm) // 2), pcm) if len(pcm) >= 2 else ()
                    rms = (sum(s * s for s in samples) / max(1, len(samples))) ** 0.5 if samples else 0.0
                    peak = max((abs(s) for s in samples), default=0)
                    folder = self.root / 'work' / 'discord-call-audio'
                    folder.mkdir(parents=True, exist_ok=True)
                    fname = 'turn-' + self.agent.lower() + '-' + str(int(time.time())) + '.wav'
                    (folder / fname).write_bytes(wav_bytes)
                    self._debug('turn_saved', {'file': fname, 'duration_s': round(len(pcm) / 32000, 2), 'rms': round(rms, 1), 'peak': peak})
                except Exception:
                    pass
                # v7: transcribe the ffmpeg-resampled RAW turn first.
                # The old downmixed turn is the fallback, never the
                # only source, so a resample failure cannot silence
                # the call. Whisper on the raw path is the voice-
                # message pipeline, which is proven to work.
                transcript = None
                if raw_pcm48:
                    try:
                        wav_raw = resample_pcm48_to_16k_wav(raw_pcm48)
                        if wav_raw:
                            try:
                                folder = self.root / 'work' / 'discord-call-audio'
                                folder.mkdir(parents=True, exist_ok=True)
                                (folder / ('turn-' + self.agent.lower() + '-' + str(int(time.time())) + '-raw.wav')).write_bytes(wav_raw)
                            except Exception:
                                pass
                            transcript = await self.loop.run_in_executor(
                                None, lambda: transcribe(self.root, wav_raw, ".wav"))
                            self._debug('transcript_source', {'source': 'raw48'})
                    except Exception as error:
                        self._debug('raw_transcribe_failed', {'error': str(error)[:120]})
                        transcript = None
                if transcript is None:
                    transcript = await self.loop.run_in_executor(
                        None, lambda: transcribe(self.root, wav_bytes, ".wav"))
                    self._debug('transcript_source', {'source': 'turn16k'})
            except Exception:
                # v8: a no-speech turn must be answered BY VOICE, not
                # just by a text note that may never land. Gemini
                # saying "no speech" is not an error to hide -- tell
                # James out loud so he knows she heard a turn but
                # could not understand it.
                # v13.3: spoken only, addressed to whoever spoke,
                # never posted as text. A text fallback used to land
                # in the staff floor as a bot message, where the
                # other agents then answered it -- exactly the
                # cascade James reported. Speaking it addresses the
                # human/agent directly, and other agents skip
                # no-speech notes (see the skip below).
                _who = voice_speaker_for(speaker_id)
                _first = _who.split(',')[0].strip() if _who else ''
                note = ((_first + ", ") if _first else "") + "I couldn't quite make that out. Say it again a little slower."
                try:
                    spoken = await self.loop.run_in_executor(
                        None, lambda: speak(self.root, self.agent, note))
                    self.log("discord-call-reply", note, provider=spoken.get("provider"))
                    _flock = self.supervisor.voice_floor_lock(self.channel_id)
                    async with _flock:
                        await self._play(spoken["data"])
                except Exception:
                    pass
                return
            transcript = transcript.strip()
            self.log("discord-call", transcript)
            # v13.3: another agent's spoken 'I couldn't understand'
            # note is not a turn to answer. Without this, Morgan
            # answers Avery's note, Avery answers Morgan's, and so
            # on -- the voice version of the text cascade.
            if str(speaker_id) in STAFF_BOT_IDS and is_no_speech_note(transcript):
                self._debug('voice_nospeech_skip', {'speaker': STAFF_BOT_IDS.get(str(speaker_id))})
                return
            if truncated:
                # v13.3: no text post for the same cascade reason;
                # the answer that follows is based on the first
                # minute, which is what the user hears.
                self._debug('turn_truncated', {'agent': self.agent})
            if transcript.lower().strip(" .!,?") in STOP_WORDS:
                return
            # Meeting leader: a peer agent's turn she answers counts as
            # that agent's update, so the agenda context stays current.
            if getattr(self, "meeting_topic", None):
                _peer = STAFF_BOT_IDS.get(str(speaker_id))
                if _peer and _peer != self.agent:
                    self.meeting_updated.add(_peer)
                    try:
                        self.supervisor.meeting_mark_updated(self.channel_id, _peer)
                    except Exception:
                        pass
            _meeting_ctx = ""
            try:
                _meeting_ctx = self.supervisor._meeting_context(self)
            except Exception:
                _meeting_ctx = ""
            body = transcript + "\n\n" + (_meeting_ctx + "\n\n" if _meeting_ctx else "") + CALL_SUFFIX
            if interrupted:
                body = INTERRUPTION_NOTE + "\n\n" + body
            # v12 multi-agent floor: decide who answers this turn,
            # then serialise multi-agent answers on the floor lock
            # (acquired here, released in the finally below) so
            # everyone speaks one after another, never overlapping.
            try:
                _agents_in_channel = self.supervisor.voice_agents_in_channel(self.channel_id)
            except Exception:
                _agents_in_channel = [self.agent]
            try:
                _last_agent = self.supervisor.voice_floor_last.get(str(self.channel_id))
            except Exception:
                _last_agent = None
            # Meeting agenda routing: when the leader speaks, the next
            # agent in the agenda answers -- regardless of transcript
            # content, because agent TTS degrades through Discord and
            # the name is often misheard. When a participant speaks
            # (their update), the leader answers to acknowledge and
            # move on. Human turns still use the normal routing.
            _should_answer = None
            _st = self.supervisor.meeting_state.get(str(self.channel_id))
            if _st and str(speaker_id) in STAFF_BOT_IDS:
                _speaker_agent = STAFF_BOT_IDS.get(str(speaker_id))
                if _speaker_agent == _st.get('leader'):
                    _next = self.supervisor.meeting_next_responder(self.channel_id)
                    _should_answer = (self.agent == _next) if _next else False
                elif getattr(self, "meeting_topic", None):
                    _should_answer = True
            if _should_answer is None:
                _should_answer = decide_voice_answer(_agents_in_channel, self.agent, transcript, _last_agent)
            if not _should_answer:
                self._debug('voice_floor_skip', {'agents': _agents_in_channel, 'last': _last_agent})
                return
            if len(_agents_in_channel) > 1:
                _floor_lock = self.supervisor.voice_floor_lock(self.channel_id)
                await _floor_lock.acquire()
            # v13 agent-to-agent loop cap: a peer agent's turn counts
            # toward the channel's agent-turn budget; a human turn
            # resets it, because the human is back in control.
            _is_peer_turn = str(speaker_id) in STAFF_BOT_IDS
            try:
                _chan_key = str(self.channel_id)
                if _is_peer_turn:
                    _count = int(getattr(self.supervisor, "voice_agent_turns", {}).get(_chan_key, 0))
                    if not voice_agent_turn_allowed(_count):
                        self._debug('voice_agent_loop_cap', {'count': _count, 'cap': VOICE_AGENT_TURN_CAP})
                        return
                    self.supervisor.voice_agent_turns[_chan_key] = _count + 1
                else:
                    if hasattr(self.supervisor, "voice_agent_turns"):
                        self.supervisor.voice_agent_turns[_chan_key] = 0
            except Exception:
                pass
            # Share / present (Nov 13): "share the X", "next slide",
            # "go to slide 3", "present the X" are handled directly --
            # post the file to the call's text channel and speak a short
            # ack, without the LLM or tool path. A share only fires when
            # the file actually exists, so creation requests still go
            # to the design tool path below.
            _share_cmd = _parse_share_command(transcript)
            if _share_cmd is not None:
                _kind, _arg = _share_cmd
                _ack = None
                try:
                    if _kind == 'share':
                        _found = find_shareable_file(self.root, _arg)
                        if _found is not None and _found.is_file():
                            self.share_file(_found)
                            _ack = "Done. I posted %s in chat." % _found.name
                        elif _found is not None and _found.is_dir():
                            _slides = list_deck_slides(_found)
                            if _slides:
                                _pos = self.start_presentation(_found.name, _slides)
                                _ack = "Presenting %s, slide 1 of %d. Say next slide when you are ready." % (_found.name, _pos[1])
                    elif _kind == 'present':
                        _found = find_shareable_file(self.root, _arg) if _arg else None
                        if _found is not None and _found.is_dir():
                            _slides = list_deck_slides(_found)
                            if _slides:
                                _pos = self.start_presentation(_found.name, _slides)
                                _ack = "Presenting %s, slide 1 of %d. Say next slide when you are ready." % (_found.name, _pos[1])
                        elif _found is not None and _found.is_file():
                            self.share_file(_found)
                            _ack = "Done. I posted %s in chat." % _found.name
                    elif _kind == 'next':
                        _pos = self.next_slide()
                        if _pos:
                            _ack = "Slide %d of %d." % _pos
                        else:
                            _ack = "That was the last slide."
                    elif _kind == 'prev':
                        _pos = self.prev_slide()
                        if _pos:
                            _ack = "Slide %d of %d." % _pos
                        else:
                            _ack = "We are already on the first slide."
                    elif _kind == 'goto':
                        _pres = getattr(self, 'presentation', None)
                        if _pres and _pres.get('slides'):
                            _pos = self.show_slide(int(_arg) - 1)
                            _ack = "Slide %d of %d." % _pos
                except Exception as _share_err:
                    self._debug('voice_share_failed', {'error': str(_share_err)[:120]})
                    _ack = None
                if _ack:
                    try:
                        self.supervisor.voice_floor_last[str(self.channel_id)] = self.agent
                    except Exception:
                        pass
                    try:
                        _frames, _err = await self._play_pcm_stream(
                            stream_tts_pcm_chunks(self.root, self.agent, _ack))
                    except Exception:
                        pass
                    return
                # No file/presentation matched: fall through to the normal
                # path (the LLM/tool path answers, e.g. a design request).
            # v13 voice carries all chat commands: if the turn needs
            # tools (email, slides, docs, reports, files, web, ...),
            # run the full chat.ask tool path first -- the fast
            # cascade has no tools and would otherwise invent a
            # result. The tool answer is posted to the call's text
            # channel while the call is live (with its link, when
            # there is one), and only a short summary is spoken,
            # so a URL is never read aloud letter by letter.
            _needs_tools = False
            try:
                _needs_tools = bool(self.chat is not None and self.chat.needs_tools(transcript))
            except Exception:
                _needs_tools = False
            _design_intent = voice_tool_intent(transcript)
            if _design_intent:
                _needs_tools = True
            if _needs_tools:
                self._debug('voice_tool_turn', {'transcript': transcript[:120]})
                # v13.1 detached tool work: the tool runs in a
                # background executor future that no voice turn can
                # cancel. An interruption (barge-in, a new turn, a
                # cancelled answer task) only stops speech, never
                # the tool. The tool's callback -- not the answer
                # task -- posts the result to the text channel when
                # it finishes, even if the call has moved on or
                # ended, and speaks a short summary only if the
                # agent is idle at that moment.
                if is_duplicate_tool_request(transcript, getattr(self, "tool_requests", [])):
                    self._debug('voice_tool_duplicate', {'transcript': transcript[:120]})
                    ack = "I'm already working on that one. I'll post the result in chat when it's done."
                    try:
                        _frames, _err = await self._play_pcm_stream(
                            stream_tts_pcm_chunks(self.root, self.agent, ack))
                    except Exception:
                        pass
                    return
                try:
                    self.supervisor.voice_floor_last[str(self.channel_id)] = self.agent
                except Exception:
                    pass
                _session = self
                _agent = self.agent
                _speaker = voice_speaker_for(speaker_id)
                _transcript = transcript
                _session.tool_requests.append(_transcript)
                def _tool_done(fut):
                    try:
                        _session.tool_requests.remove(_transcript)
                    except ValueError:
                        pass
                    try:
                        answer = fut.result()
                    except Exception as error:
                        _session._debug('voice_tool_failed', {'error': str(error)[:180]})
                        _session._post_text("I hit an error finishing that task: " + str(error)[:180])
                        return
                    if not answer:
                        return
                    _session.log("discord-call-reply", answer, provider="chat tools")
                    posted = _session._post_text_chunked(answer)
                    _session._debug('voice_tool_posted', {'chunks': posted})
                    # Voice rule (James, Nov 13): never read an action
                    # result aloud. The full result is already posted in
                    # the text channel; voice only says it is there.
                    if "http" in answer:
                        summary = "Done. I posted the result and the link in chat."
                    else:
                        summary = "Done. I posted the result in chat."
                    try:
                        _session.loop.call_soon_threadsafe(
                            lambda: asyncio.ensure_future(_session._speak_tool_summary(summary)))
                    except Exception:
                        pass
                _chat_body = _transcript
                if _design_intent:
                    # 'Get me five designs' does not match chat.ask's
                    # own design verb list, so say explicitly that
                    # the design tool must run, not just be described.
                    _chat_body = _transcript + "\n\nUse the design tool to create the requested design(s) and post the result, do not just describe them."
                _future = self.loop.run_in_executor(
                    None, lambda: self.chat.ask(_agent, _chat_body, str(uuid.uuid4()), source="discord", speaker=_speaker))
                _future.add_done_callback(_tool_done)
                # Immediate acknowledgement, so the user knows the
                # work is running and can keep talking. Cancelling
                # this acknowledgement (barge-in) stops only this
                # speech, not the background tool future.
                ack = "On it. I'll keep working on that in the background and post the result in chat when it's done."
                try:
                    _frames, _err = await self._play_pcm_stream(
                        stream_tts_pcm_chunks(self.root, self.agent, ack))
                    if _frames == 0 and _err is not None:
                        raise _err
                except Exception:
                    try:
                        spoken = await self.loop.run_in_executor(
                            None, lambda: speak(self.root, self.agent, ack))
                        await self._play(spoken["data"])
                    except Exception:
                        pass
                return
            # v11 cascade (old voices, streaming): stream the fast
            # Gemini answer sentence by sentence, synthesising each
            # sentence in the agent's old Gemini voice and playing
            # it at once, instead of waiting for the full reply and
            # then rendering it as one clip. First audio lands once
            # the first sentence exists (STT + first sentence of
            # LLM + first sentence of TTS), not after the whole
            # reply. A barge-in cancels this task, which stops the
            # stream and the playback; the stop flag tells the
            # producer thread to quit promptly.
            _t_answer0 = time.monotonic()
            _stop = threading.Event()
            _sent_q = queue.Queue()
            _played = 0
            _stream_error = None
            _spoken_text = []
            _llm_provider = [""]
            def _feed_sentences():
                # v12: #2 Groq first (0.28 s first sentence measured),
                # #1 Gemini Flash-Lite on any Groq failure. Only if
                # both fail does the queue get an error. The finally
                # always puts exactly one None sentinel, or the
                # consumer would wait forever on a successful stream.
                try:
                    _err = None
                    for _fn, _name in ((stream_groq_answer_sentences, "groq"),
                                       (stream_gemini_answer_sentences, "gemini")):
                        try:
                            for sentence in _fn(
                                    self.root, self.agent, transcript,
                                    voice_speaker_for(speaker_id), interrupted, _stop):
                                _sent_q.put(sentence)
                            _llm_provider[0] = _name
                            return
                        except Exception as error:
                            _err = error
                            if _stop.is_set():
                                break
                            continue
                    _sent_q.put(_err or RuntimeError("Voice LLM failed."))
                finally:
                    _sent_q.put(None)

            _feed_thread = threading.Thread(target=_feed_sentences, daemon=True)
            _feed_thread.start()
            try:
                while True:
                    if self.closed.is_set():
                        _stop.set()
                        break
                    sentence = await self.loop.run_in_executor(
                        None, lambda: _queue_get_sentence(_sent_q, _stop))
                    if sentence is None:
                        break
                    if isinstance(sentence, Exception):
                        _stream_error = sentence
                        break
                    _spoken_text.append(sentence)
                    # v12 streaming TTS: play PCM chunks as they
                    # arrive (first chunk ~0.65 s offline) instead
                    # of waiting for a full sentence WAV. The
                    # callback logs first audio when the first
                    # frame is actually queued for playback.
                    _first_cb_done = [False]
                    def _first_audio_cb(_t0=_t_answer0, _done=_first_cb_done):
                        if not _done[0]:
                            _done[0] = True
                            self._debug('cascade_first_audio', {'ms_from_answer': int((time.monotonic() - _t0) * 1000), 'mode': 'streaming'})
                    try:
                        _frames, _tts_err = await self._play_pcm_stream(
                            stream_tts_pcm_chunks(self.root, self.agent, sentence),
                            first_audio_callback=_first_audio_cb)
                        if _frames == 0 and _tts_err is not None:
                            raise _tts_err
                    except Exception as terror:
                        self._debug('cascade_tts_fallback', {'error': str(terror)[:120]})
                        spoken = await self.loop.run_in_executor(
                            None, lambda sentence=sentence: speak(self.root, self.agent, sentence))
                        if self.closed.is_set():
                            _stop.set()
                            break
                        if _played == 0:
                            self._debug('cascade_first_audio', {'ms_from_answer': int((time.monotonic() - _t_answer0) * 1000)})
                        _played += 1
                        await self._play(spoken["data"])
                        continue
                    if self.closed.is_set():
                        _stop.set()
                        break
                    _played += 1
            finally:
                _stop.set()
            self._debug('cascade_stream_done', {'played': _played, 'text': " ".join(_spoken_text)[:500], 'stream_error': str(_stream_error)[:120] if _stream_error else None, 'llm_provider': _llm_provider[0], 'llm_stream': dict(_LAST_LLM_STREAM), 'tts_stream': dict(_LAST_TTS_STREAM)})
            if self.closed.is_set():
                return
            if _played:
                self.log("discord-call-reply", " ".join(_spoken_text), provider="Gemini text-to-speech")
                try:
                    self.supervisor.voice_floor_last[str(self.channel_id)] = self.agent
                except Exception:
                    pass
                return
            # Streaming produced nothing: fall back to the old
            # non-streaming fast path, then the full chat engine,
            # with the same sentence-by-sentence playback as v9.
            if _stream_error is not None:
                self._debug('cascade_stream_failed', {'error': str(_stream_error)[:120]})
            _t_answer0 = time.monotonic()
            try:
                answer = await self.loop.run_in_executor(
                    None, lambda: voice_answer_gemini(
                        self.root, self.agent, transcript,
                        voice_speaker_for(speaker_id), interrupted))
                self._debug('voice_answer_path', {'path': 'gemini_fast', 'ms': int((time.monotonic() - _t_answer0) * 1000)})
            except Exception as error:
                self._debug('voice_answer_fallback', {'error': str(error)[:120]})
                answer = await self.loop.run_in_executor(
                    None, lambda: self.chat.ask(self.agent, body, str(uuid.uuid4()), source="discord", speaker=voice_speaker_for(speaker_id)))
            if self.closed.is_set():
                return
            sentences = split_sentences(answer) or [answer]
            self.log("discord-call-reply", answer, provider="Gemini text-to-speech")
            _t_first = None
            for sentence in sentences:
                if self.closed.is_set():
                    return
                spoken = await self.loop.run_in_executor(
                    None, lambda sentence=sentence: speak(self.root, self.agent, sentence))
                if self.closed.is_set():
                    return
                if _t_first is None:
                    _t_first = time.monotonic()
                    self._debug('voice_first_audio', {'ms_from_turn': 'see turn_saved time', 'answer_ms': int((_t_first - _t_answer0) * 1000)})
                await self._play(spoken["data"])
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._post_text("I hit an error answering that. Try again in a moment.")
            try:
                state_path = self.root / "work" / "discord-voice-state.json"
                state = {}
                try:
                    state = json.loads(state_path.read_text())
                except (OSError, ValueError):
                    pass
                state[self.agent] = {"lastError": str(error)[:180]}
                state_path.write_text(json.dumps(state))
            except Exception:
                pass
        finally:
            if _floor_lock is not None:
                try:
                    if _floor_lock.locked():
                        _floor_lock.release()
                except Exception:
                    pass
            # Only the current task clears busy: a cancelled older
            # task must not clear the flag for its replacement.
            if self.generation_task is asyncio.current_task():
                self.busy = False

    async def _play_pcm_stream(self, pcm_iterable, first_audio_callback=None):
        """Play a streaming 24 kHz mono PCM iterable into Discord.

        Producer thread upsamples 960-byte frames to 3840-byte
        48 kHz stereo frames and queues them; the Discord source
        reads frames, returning silence while the queue is empty
        and b'' at the end. Returns (frames_played, error_or_None).
        Barge-in / cancellation stops playback and the producer.
        """
        import discord
        frame_q = queue.Queue(maxsize=300)
        stop_event = threading.Event()
        state = {"frames": 0, "error": None, "first_cb": False}
        def _producer():
            buf = bytearray()
            try:
                for chunk in pcm_iterable:
                    if stop_event.is_set():
                        break
                    if not chunk:
                        continue
                    buf += chunk
                    while len(buf) >= 960 and not stop_event.is_set():
                        frame = _upsample_24k_mono_frame(bytes(buf[:960]))
                        del buf[:960]
                        frame_q.put(frame)
                        if first_audio_callback is not None and not state["first_cb"]:
                            state["first_cb"] = True
                            try:
                                first_audio_callback()
                            except Exception:
                                pass
                if buf and not stop_event.is_set():
                    padded = bytes(buf) + b"\x00" * (960 - len(buf))
                    frame_q.put(_upsample_24k_mono_frame(padded))
                    if first_audio_callback is not None and not state["first_cb"]:
                        state["first_cb"] = True
                        try:
                            first_audio_callback()
                        except Exception:
                            pass
            except Exception as e:
                state["error"] = e
            finally:
                frame_q.put(None)
        thread = threading.Thread(target=_producer, daemon=True)
        thread.start()

        class _StreamSource(discord.AudioSource):
            def read(self):
                while True:
                    try:
                        frame = frame_q.get(timeout=0.05)
                    except queue.Empty:
                        if thread.is_alive():
                            return b"\x00" * 3840
                        return b""
                    if frame is None:
                        return b""
                    state["frames"] += 1
                    return frame
            def cleanup(self):
                pass

        finished = self.loop.create_future()
        def after(error):
            if not finished.done():
                self.loop.call_soon_threadsafe(finished.set_result, error)
        self.tracker.set_playing(True)
        self.vc.play(_StreamSource(), after=after)
        try:
            await finished
        except asyncio.CancelledError:
            if self.vc is not None and self.vc.is_playing():
                self.vc.stop_playing()
            raise
        finally:
            stop_event.set()
            self.tracker.set_playing(False)
        return state["frames"], state["error"]

    async def _play(self, ogg_bytes):
        import discord
        folder = self.root / "work" / "discord-call-audio"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.agent.lower() + "-" + uuid.uuid4().hex[:8] + ".ogg")
        path.write_bytes(ogg_bytes)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        finished = self.loop.create_future()

        def after(error):
            try:
                path.unlink()
            except OSError:
                pass
            if not finished.done():
                self.loop.call_soon_threadsafe(finished.set_result, error)

        self.tracker.set_playing(True)
        self.vc.play(discord.FFmpegPCMAudio(str(path)), after=after)
        try:
            await finished
        except asyncio.CancelledError:
            if self.vc is not None and self.vc.is_playing():
                self.vc.stop_playing()
            raise
        finally:
            self.tracker.set_playing(False)

    async def _play_wav(self, wav_bytes):
        """Play raw TTS WAV directly (cascade path).

        FFmpegPCMAudio resamples 24 kHz mono to Discord's 48 kHz
        stereo itself, so this skips the Ogg conversion that
        speak() does -- one less ffmpeg round trip per sentence.
        Same barge-in / cancellation behaviour as _play().
        """
        import discord
        folder = self.root / "work" / "discord-call-audio"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.agent.lower() + "-" + uuid.uuid4().hex[:8] + ".wav")
        path.write_bytes(wav_bytes)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        finished = self.loop.create_future()

        def after(error):
            try:
                path.unlink()
            except OSError:
                pass
            if not finished.done():
                self.loop.call_soon_threadsafe(finished.set_result, error)

        self.tracker.set_playing(True)
        self.vc.play(discord.FFmpegPCMAudio(str(path)), after=after)
        try:
            await finished
        except asyncio.CancelledError:
            if self.vc is not None and self.vc.is_playing():
                self.vc.stop_playing()
            raise
        finally:
            self.tracker.set_playing(False)

    async def _on_voice_state_update(self, member, before, after):
        if self.closed.is_set():
            return
        if getattr(member, "bot", False):
            # v13: peer agents joining/leaving are tracked, never
            # treated as a human leaving.
            if str(getattr(member, "id", "")) in STAFF_BOT_IDS:
                if after.channel is not None and str(after.channel.id) == str(self.channel_id):
                    self.peer_agent_ids.add(member.id)
                if before.channel is not None and str(before.channel.id) == str(self.channel_id):
                    if after.channel is None or str(after.channel.id) != str(self.channel_id):
                        self.peer_agent_ids.discard(member.id)
            return
        if after.channel is not None and str(after.channel.id) == str(self.channel_id):
            self.human_ids.add(member.id)
            # Nov 13, 2026: greet a human who joins after the agent. An
            # agent who joins to call a human greets an empty room, so
            # the human arrives to silence. Greet them by name, once.
            if member.id not in self._greeted_humans:
                self._greeted_humans.add(member.id)
                try:
                    name = voice_speaker_for(member.id).split(',')[0]
                except Exception:
                    name = ''
                if not name:
                    name = str(getattr(member, 'display_name', '') or getattr(member, 'name', '') or 'there').split(',')[0]
                greeting = "Hey %s, it's %s — glad you could join. Go ahead whenever you're ready." % (name, self.agent)
                try:
                    from staff.voice import speak as _speak
                    spoken = await self.loop.run_in_executor(
                        None, lambda: _speak(self.root, self.agent, greeting))
                    # Greet under the floor lock so several agents do not
                    # greet the same human at once.
                    _flock = self.supervisor.voice_floor_lock(self.channel_id)
                    async with _flock:
                        await self._play(spoken["data"])
                    self._debug('welcome_greeting', {'human': str(member.id), 'name': name})
                except Exception:
                    pass
        if before.channel is not None and str(before.channel.id) == str(self.channel_id):
            if after.channel is None or str(after.channel.id) != str(self.channel_id):
                self.human_ids.discard(member.id)
        if not self.human_ids and not self.autonomous:
            # Human-initiated call: when the humans leave, the
            # agents leave too, even if peers are still in channel
            # (each peer sees the same update and leaves itself).
            # Autonomous calls keep going until their task/cap ends.
            self._post_text("Everyone left the call, so I stepped out too.")
            await self.leave()

    def _live_speaker_name(self):
        """First name for the Live system instruction, from who is
        actually in the channel. James is the default tester; a lone
        Jaunee in the channel gets her own name, never James's."""
        try:
            james_id = 810500798655102976
            jaunee_id = 1563607455810715681
            if jaunee_id in self.human_ids and james_id not in self.human_ids:
                return "Jaunee"
        except Exception:
            pass
        return "James"

    async def start_live(self):
        """Start a Gemini Live session for this call. True on success.

        On any failure (no key, setup rejected, socket closed) this
        returns False and the caller keeps the turn-based pipeline --
        a Live failure must never kill the call outright.
        """
        try:
            from staff.voice import _gemini_api_key
            from staff.gemini_live import GeminiLiveSession, LivePlayback
        except Exception as error:
            self._debug('live_start_failed', {'error': str(error)[:120]})
            return False
        key = _gemini_api_key(self.root)
        if not key:
            self._debug('live_no_key', {})
            return False
        session_self = self
        playback = LivePlayback()

        def _on_audio(pcm24):
            playback.put_pcm24(pcm24)

        def _on_interrupted():
            playback.clear()

        def _on_turn_transcripts(in_text, out_text):
            if in_text:
                session_self.log("discord-call", in_text)
            if out_text:
                session_self.log("discord-call-reply", out_text, provider="Gemini Live")

        def _on_closed(reason):
            if not session_self.closed.is_set():
                asyncio.ensure_future(session_self._live_dropped(reason))

        live = GeminiLiveSession(
            self.agent, self._live_speaker_name(),
            _on_audio, _on_interrupted, _on_turn_transcripts, _on_closed,
            debug=self._debug)
        if not await live.start(key):
            self._debug('live_setup_failed', {})
            return False
        self.live = live
        self.live_playback = playback
        self.live_active = True
        return True

    async def _live_dropped(self, reason):
        """Live socket died mid-call: fall back to turn mode, in the
        open, instead of leaving the agent deaf for the rest of the
        call."""
        if self.closed.is_set() or not self.live_active:
            return
        self.live_active = False
        self.live = None
        try:
            if self.vc is not None and self.vc.is_playing():
                self.vc.stop_playing()
        except Exception:
            pass
        try:
            self.tracker.reset_turn()
        except Exception:
            pass
        self._debug('live_fallback', {'reason': str(reason)[:120]})
        self._post_text("The live voice link dropped, so I am back on turn-by-turn replies. Keep talking, I can still hear you.")

    def _save_live_buffer(self):
        if not self._live_buffer:
            return
        try:
            import wave as _wave
            folder = self.root / 'work' / 'discord-call-audio'
            folder.mkdir(parents=True, exist_ok=True)
            fname = 'live-stream-' + self.agent.lower() + '-' + str(int(time.time())) + '.wav'
            with _wave.open(str(folder / fname), 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(bytes(self._live_buffer))
            self._debug('live_stream_saved', {'file': fname, 'bytes': len(self._live_buffer)})
        except Exception:
            pass

    async def leave(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self._save_live_buffer()
        self.live_active = False
        if self.live is not None:
            try:
                await self.live.close()
            except Exception:
                pass
            self.live = None
        if self.generation_task is not None and not self.generation_task.done():
            self.generation_task.cancel()
        try:
            if self.vc is not None:
                if self.vc.is_playing():
                    self.vc.stop_playing()
                try:
                    self.vc.stop_listening()
                except Exception:
                    pass
                await self.vc.disconnect()
        except Exception:
            pass
        try:
            if self.client is not None:
                await self.client.close()
        except Exception:
            pass
        try:
            if self._client_task is not None and not self._client_task.done():
                self._client_task.cancel()
        except Exception:
            pass
        self.supervisor.sessions.pop(self.agent, None)


class DiscordVoiceSupervisor:
    """Owns voice sessions; one asyncio loop, one thread, N agents.

    The shared text bridge starts this lazily on the first
    /join-voice, so a dashboard with no calls running pays nothing.
    Requests arrive from bridge threads and are drained on the loop
    thread, so sessions are only ever created or removed there.
    """

    def __init__(self, root, chat, stop, bridge=None):
        self.root = Path(root)
        self.chat = chat
        self.stop = stop
        # The Discord bridge, when the supervisor runs inside it, so the
        # poller can DM James/Jaunee a voice-call invitation. Optional:
        # tests construct the supervisor without a bridge.
        self.bridge = bridge
        self.loop = None
        self.thread = None
        self.sessions = {}
        self.requests = queue.Queue()
        self.voice_floor_last = {}
        self.voice_floor_locks = {}
        self.voice_agent_turns = {}
        self.meeting_state = {}
        self._join_queue_seen = 0
        self._leave_queue_seen = 0
        # Multi-agent call fix (Nov 13): serialize joins, dedup in-progress
        # joins, and persist the queue offset so restarts do not replay.
        self._joining = set()
        self._join_lock = None
        try:
            _seen_file = self.root / "work" / "voice-join-seen.txt"
            if _seen_file.exists():
                self._join_queue_seen = int(_seen_file.read_text().strip() or 0)
            _leave_seen = self.root / "work" / "voice-leave-seen.txt"
            if _leave_seen.exists():
                self._leave_queue_seen = int(_leave_seen.read_text().strip() or 0)
        except Exception:
            pass

    def voice_agents_in_channel(self, channel_id):
        order = ["Morgan", "Avery", "Jordan", "Cameron"]
        present = [a for a, s in self.sessions.items()
                   if str(s.channel_id) == str(channel_id) and not s.closed.is_set()]
        return sorted(present, key=lambda a: order.index(a) if a in order else 99)

    def voice_floor_lock(self, channel_id):
        key = str(channel_id)
        if key not in self.voice_floor_locks:
            self.voice_floor_locks[key] = asyncio.Lock()
        return self.voice_floor_locks[key]

    def token(self, agent):
        return dotenv_values(self.root / ".env").get("DISCORD_" + agent.upper() + "_BOT_TOKEN")

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        if getattr(self, "_join_poll_thread", None) is None or not self._join_poll_thread.is_alive():
            self._join_poll_thread = threading.Thread(target=self._poll_join_queue, daemon=True)
            self._join_poll_thread.start()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def request_join(self, agent, guild_id, channel_id, text_channel=None, autonomous=False, reason=""):
        self.start()
        self.requests.put(("join", agent, guild_id, channel_id, text_channel, autonomous, reason))
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._drain)

    def request_autonomous_join(self, agents, guild_id, channel_id, reason="", text_channel=None, meeting_topic=None, meeting_leader=None, autonomous=True):
        """Join agents on their own, from a file-queue request.

        Agent cycles (which run outside the bridge process) cannot
        call this supervisor directly, so they append a JSON line to
        work/voice-join-requests.jsonl (see the voice_join agent
        action) and the poller below picks it up. This method is
        the in-process version for bridge/dashboard callers.
        """
        for agent in agents:
            # Meeting leader info rides on the join request queue item.
            _meeting = None
            if meeting_topic and agent == meeting_leader:
                _meeting = (meeting_topic, list(agents))
            self.requests.put(("join", agent, guild_id, channel_id, text_channel, bool(autonomous), reason, _meeting))
            if self.loop is not None:
                self.loop.call_soon_threadsafe(self._drain)

    def _poll_join_queue(self):
        """Daemon poller: autonomous join requests + duration cap.

        Runs every 10 s while the supervisor lives. A request is a
        JSON line {agents, guild_id, channel_id, reason, text_channel}.
        Autonomous calls are capped at VOICE_AUTONOMOUS_MAX_SECONDS
        (30 min): the agents are then asked to leave, and their
        tool results are already in the text channels from their
        turns, so nothing is lost by ending the call.
        """
        import time as _time
        while True:
            try:
                if self.stop is not None and getattr(self.stop, "is_set", lambda: False)():
                    return
            except Exception:
                pass
            try:
                path = self.root / "work" / "voice-join-requests.jsonl"
                if path.exists():
                    lines = path.read_text().splitlines()
                    for line in lines[self._join_queue_seen:]:
                        self._join_queue_seen += 1
                        try:
                            req = json.loads(line)
                        except ValueError:
                            continue
                        agents = req.get("agents") or []
                        if isinstance(agents, str):
                            agents = [a.strip() for a in agents.split(",") if a.strip()]
                        guild_id = req.get("guild_id") or "1559986506989568064"
                        channel_id = req.get("channel_id") or "1559986508000133183"
                        self.request_autonomous_join(
                            agents, guild_id, channel_id,
                            reason=req.get("reason", ""), text_channel=req.get("text_channel"),
                            meeting_topic=req.get("meeting_topic"),
                            meeting_leader=req.get("requested_by"),
                            autonomous=req.get("autonomous", True))
                        # Nov 13, 2026: an agent can call James and Jaunee
                        # on voice. A bot cannot ring a user, so the agent(s)
                        # join the voice channel and the person gets a DM
                        # inviting them to join it.
                        humans = req.get("humans") or []
                        if isinstance(humans, str):
                            humans = [h.strip() for h in humans.split(",") if h.strip()]
                        if humans and getattr(self, "bridge", None) is not None:
                            caller = req.get("requested_by") or (agents[0] if agents else "Morgan")
                            for human in humans:
                                user_id = HUMAN_VOICE_IDS.get(str(human).strip().title())
                                if not user_id:
                                    continue
                                try:
                                    self.bridge.invite_to_voice(
                                        user_id, caller, guild_id, channel_id,
                                        reason=req.get("reason", ""))
                                except Exception:
                                    pass
                    # Persist the queue offset so a restart does not replay.
                    try:
                        (self.root / "work" / "voice-join-seen.txt").write_text(str(self._join_queue_seen))
                    except Exception:
                        pass
                # Leave requests (Nov 13): /leave-voice writes a line to
                # voice-leave-requests.jsonl; the poller picks it up so a
                # leave works even if the slash handler's supervisor is
                # not the one holding the session.
                try:
                    _lpath = self.root / "work" / "voice-leave-requests.jsonl"
                    if _lpath.exists():
                        _llines = _lpath.read_text().splitlines()
                        for _lline in _llines[self._leave_queue_seen:]:
                            self._leave_queue_seen += 1
                            try:
                                _lreq = json.loads(_lline)
                            except ValueError:
                                continue
                            _lagent = str(_lreq.get("agent") or "").strip().title()
                            if _lagent:
                                self.request_leave(_lagent)
                        (self.root / "work" / "voice-leave-seen.txt").write_text(str(self._leave_queue_seen))
                except Exception:
                    pass
                # Duration cap for autonomous sessions.
                now = _time.time()
                for agent, session in list(self.sessions.items()):
                    try:
                        if getattr(session, "autonomous", False) and session.autonomous_started_at:
                            if now - session.autonomous_started_at > VOICE_AUTONOMOUS_MAX_SECONDS:
                                self._post_text(agent, session.text_channel,
                                    "Autonomous discussion time is up (30 minutes), so I'm stepping out. Results from the discussion are in the channels above.")
                                self.request_leave(agent)
                    except Exception:
                        pass
            except Exception:
                pass
            _time.sleep(10)

    def request_leave(self, agent):
        self.start()
        self.requests.put(("leave", agent, None, None, None))
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._drain)

    def _drain(self):
        while True:
            try:
                item = self.requests.get_nowait()
            except queue.Empty:
                return
            if len(item) == 8:
                kind, agent, guild_id, channel_id, text_channel, autonomous, reason, meeting = item
            elif len(item) == 7:
                kind, agent, guild_id, channel_id, text_channel, autonomous, reason = item
                meeting = None
            else:
                kind, agent, guild_id, channel_id, text_channel = item
                autonomous, reason, meeting = False, "", None
            if kind == "join":
                asyncio.ensure_future(self._do_join(agent, guild_id, channel_id, text_channel, autonomous, reason, meeting))
            else:
                asyncio.ensure_future(self._do_leave(agent))

    async def _do_join(self, agent, guild_id, channel_id, text_channel, autonomous=False, reason="", meeting=None):
        if agent in self.sessions:
            self._post_text(agent, text_channel, "I'm already in a call. Use /leave-voice first if you want me somewhere else.")
            return
        if agent in self._joining:
            return
        self._joining.add(agent)
        # Concurrent joins (Nov 13): the join lock + settle delay broke
        # DAVE group formation -- the first agent joins an empty channel
        # and its session stays pending forever, and later joiners cannot
        # add to it. Concurrent joins let the gateway form the group
        # atomically (proven 13:47/13:53). Greetings still serialize
        # via the floor lock.
        try:
            await self._do_join_locked(agent, guild_id, channel_id, text_channel, autonomous, reason, meeting)
        finally:
            self._joining.discard(agent)
        return

    async def _do_join_locked(self, agent, guild_id, channel_id, text_channel, autonomous=False, reason="", meeting=None):
        if agent in self.sessions:
            return
        # v12 multi-agent calls: any number of agents may join
        # the same channel. Speaking order is decided per turn in
        # _answer (named agent / everyone / floor leader) and
        # serialised by the floor lock, so they talk one after
        # another instead of over each other.
        session = VoiceSession(self, agent, guild_id, channel_id, text_channel)
        session.autonomous = bool(autonomous)
        if autonomous:
            session.autonomous_started_at = time.time()
        try:
            await session.start()
        except Exception as error:
            self._post_text(agent, text_channel, "I could not join that voice channel: " + str(error)[:180])
            return
        self.sessions[agent] = session
        if meeting:
            session.meeting_topic, session.meeting_agents = meeting[0], meeting[1]
            self.meeting_state[str(channel_id)] = {
                'leader': agent, 'topic': meeting[0],
                'agents': list(meeting[1]), 'updated': set()}
            asyncio.ensure_future(self._meeting_opening(session))
        if autonomous and reason:
            self._post_text(agent, text_channel, "Joined to discuss: " + str(reason)[:300])
        # v11 cascade default: join straight to the TTS greeting in
        # the agent's old Gemini voice and the streaming cascade
        # turn pipeline. Live is no longer tried on join -- its
        # prebuilt voices cannot be the agents' old voices, and
        # James chose the cascade. start_live() stays in the code
        # for a future opt-in; set live_ok True to re-enable it.
        live_ok = False
        if live_ok:
            try:
                import discord as _discord

                class _LiveSource(_discord.AudioSource):
                    def read(self):
                        return session.live_playback.read_frame()

                    def cleanup(self):
                        pass

                session.live_source = _LiveSource()
                session.vc.play(session.live_source)
                session.log("discord-call-join", agent + " joined voice channel " + str(channel_id))
                await session.live.send_text(
                    "Say a brief greeting: you are " + agent + ", you are in "
                    "the call now, tell " + session._live_speaker_name() +
                    " to go ahead whenever they are ready.")
                session._debug('post_greeting', {**session._vc_state(), 'humans_in_channel': sorted(session.human_ids), 'mode': 'live'})
                return
            except Exception as error:
                # Live playback failed: tear Live down and fall
                # through to the TTS greeting + turn mode, rather
                # than leaving a call that can hear but never speak.
                session._debug('live_play_failed', {'error': str(error)[:120]})
                session.live_active = False
                try:
                    await session.live.close()
                except Exception:
                    pass
                session.live = None
        # Greet on join: before this, an agent who joined said nothing
        # until a full turn was detected, so joining and waiting in
        # silence looked like a dead call. A short greeting proves
        # the voice path works and tells the human to go ahead.
        try:
            from staff.voice import speak
            spoken = await session.loop.run_in_executor(
                None, lambda: speak(session.root, agent, "Hey, it's " + agent + " — I'm in the call now, go ahead whenever you're ready."))
            session.log("discord-call-join", agent + " joined voice channel " + str(channel_id))
            # Greet under the floor lock so multiple agents joining together
            # do not talk over each other on entry.
            _flock = self.voice_floor_lock(channel_id)
            async with _flock:
                await session._play(spoken["data"])
            # Humans present at join heard this greeting; mark them so
            # the welcome-greeting on voice-state-update does not
            # greet them a second time. (Nov 13, 2026.)
            session._greeted_humans.update(session.human_ids)
            session._debug('post_greeting', {**session._vc_state(), 'humans_in_channel': sorted(session.human_ids)})
        except Exception:
            session._post_text("I'm in the voice channel now — go ahead and talk, I'll answer by voice.")
        # DAVE stuck-pending recovery: if this session never became ready
        # (joined an empty channel), rejoin once others are present.
        try:
            asyncio.ensure_future(self._rejoin_if_stuck(
                agent, guild_id, channel_id, text_channel, autonomous, reason, meeting))
        except Exception:
            pass

    def meeting_next_responder(self, channel_id):
        """In a meeting, who answers the leader's turn? First agent in
        agenda order (excluding the leader) who has not yet updated.
        Returns None when there is no meeting or everyone updated."""
        st = self.meeting_state.get(str(channel_id))
        if not st:
            return None
        for a in st.get('agents') or []:
            if a != st.get('leader') and a not in st.get('updated', set()):
                return a
        return None

    def meeting_mark_updated(self, channel_id, agent):
        st = self.meeting_state.get(str(channel_id))
        if st is not None and agent:
            st.setdefault('updated', set()).add(agent)

    def _meeting_context(self, session):
        """Prompt context for the meeting leader, so her LLM drives the agenda."""
        if not session.meeting_topic:
            return ""
        present = [a for a in session.meeting_agents if a != session.agent]
        updated = sorted(session.meeting_updated)
        remaining = [a for a in present if a not in session.meeting_updated]
        humans = "James and/or Jaunee are in the call too; let them speak whenever they want, and answer them directly." if session.human_ids else "No humans are in the call; this is an agents-only meeting."
        return (
            "You are leading a voice meeting on: " + str(session.meeting_topic) + ". "
            "Agents in the call: " + ", ".join(present) + ". " + humans + " "
            "Ask each agent for a brief status update in turn, one at a time, by name. "
            "Already updated: " + (", ".join(updated) if updated else "nobody yet") + ". "
            "Still to hear from: " + (", ".join(remaining) if remaining else "everyone has updated") + ". "
            "After an agent gives their update, thank them briefly and ask the next agent. "
            "When every agent has updated, give a brief spoken summary of the key points and close the meeting."
        )

    async def _meeting_opening(self, session):
        """Proactive meeting opening: wait for everyone to join, then open."""
        try:
            import time as _time
            deadline = _time.time() + 30
            while _time.time() < deadline:
                if session.closed.is_set():
                    return
                present = self.voice_agents_in_channel(session.channel_id)
                if all(a in present for a in session.meeting_agents):
                    break
                await asyncio.sleep(2.0)
            if session.closed.is_set():
                return
            present = [a for a in session.meeting_agents if a != session.agent]
            if not present:
                return
            humans_note = " James is here too." if session.human_ids else ""
            opening = (
                "Let's start our meeting on " + str(session.meeting_topic) + "." + humans_note +
                " Quick round of updates. " + present[0] + ", what's your update?"
            )
            from staff.voice import speak as _speak
            spoken = await session.loop.run_in_executor(
                None, lambda: _speak(session.root, session.agent, opening))
            _flock = self.voice_floor_lock(session.channel_id)
            async with _flock:
                await session._play(spoken["data"])
            session._debug('meeting_opening', {'topic': str(session.meeting_topic), 'first': present[0]})
        except Exception as error:
            session._debug('meeting_opening_failed', {'error': str(error)[:120]})

    async def _rejoin_if_stuck(self, agent, guild_id, channel_id, text_channel, autonomous=False, reason="", meeting=None):
        """One-time rejoin for a DAVE session stuck pending (epoch 0)."""
        try:
            await asyncio.sleep(15.0)
            session = self.sessions.get(agent)
            if session is None or session.closed.is_set():
                return
            if getattr(session, '_rejoin_tried', False):
                return
            conn = getattr(session.vc, '_connection', None) if session.vc else None
            sess = getattr(conn, 'dave_session', None) if conn else None
            if sess is not None and getattr(sess, 'ready', False):
                return
            if sess is not None and getattr(sess, 'epoch', 0):
                return
            # Still pending: only rejoin if others are in the channel.
            present = self.voice_agents_in_channel(channel_id)
            others = [a for a in present if a != agent]
            if not others and not session.human_ids:
                return
            session._rejoin_tried = True
            session._debug('dave_rejoin_stuck', {'epoch': getattr(sess, 'epoch', None) if sess else None})
            try:
                await session.leave()
            except Exception:
                pass
            self.sessions.pop(agent, None)
            self._joining.discard(agent)
            await asyncio.sleep(2.0)
            await self._do_join(agent, guild_id, channel_id, text_channel, autonomous, reason, meeting)
        except Exception as error:
            try:
                session = self.sessions.get(agent)
                if session is not None:
                    session._debug('dave_rejoin_failed', {'error': str(error)[:120]})
            except Exception:
                pass

    async def _do_leave(self, agent):
        session = self.sessions.get(agent)
        if session is not None:
            await session.leave()

    def _post_text(self, agent, channel_id, text):
        token = self.token(agent)
        if not token or not channel_id:
            return
        _discord_post_message(token, channel_id, text)
