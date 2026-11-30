"""Short-lived conversation context for the WhatsApp classifier."""

import json
import re
import time
from collections import OrderedDict, deque
from threading import Lock

MAX_TURNS = 6
MAX_CHATS = 4096
MAX_AGE = 30 * 60
MAX_MESSAGE_BYTES = 1200
MAX_HISTORY_BYTES = 2200
REDACTIONS = (
    (re.compile(r"\b[\w.+-]+@[\w.-]+\b"), "[contacto]"),
    (re.compile(r"(?i)(?:https?://|www\.)[^\s]+|(?:[\w-]+\.)+[a-z]{2,}(?:/[^\s]*)?"), "[enlace]"),
    (re.compile(r"(?<!\w)#[0289PYLQGRJCUVO]{3,15}\b", re.I), "[tag]"),
    (re.compile(r"(?<!\w)\+?(?:\d[\s().-]*){6,}\d(?!\w)"), "[número]"),
    (re.compile(r"(?i)\b(?:[a-f0-9]{20,}|(?:sk|gsk)[_-][\w-]{8,}|AIza[\w-]{20,})\b"), "[código]"),
)


def clean(text):
    for pattern, replacement in REDACTIONS:
        text = pattern.sub(replacement, text)
    text = " ".join(text.split())
    return text.encode("utf-8")[:MAX_MESSAGE_BYTES].decode("utf-8", errors="ignore")


def classifier_input(message, history, situation=None):
    turns = []
    size = 0
    for earlier, hint in reversed(history):
        turn = {"mensaje": earlier, "bot": hint}
        size += len(json.dumps(turn, ensure_ascii=False).encode("utf-8"))
        if size > MAX_HISTORY_BYTES:
            break
        turns.append(turn)
    payload = {"historial": turns[::-1], "mensaje_actual": clean(message)}
    if situation:
        payload["situacion"] = situation
    return json.dumps(payload, ensure_ascii=False)


class RecentChats:
    def __init__(self):
        self._lock = Lock()
        self._chats = OrderedDict()

    def history(self, key, event):
        now = time.monotonic()
        with self._lock:
            return tuple((message, hint) for at, event_id, message, hint, _ in self._chats.get(key, ())
                         if event_id != event and now - at < MAX_AGE)

    def offered_clans(self, key):
        now = time.monotonic()
        with self._lock:
            return {tag for at, _, _, _, offered in self._chats.get(key, ())
                    if now - at < MAX_AGE for tag in offered}

    def remember(self, key, event, message, hint, *, offered=()):
        if not event:
            return
        message = clean(message)
        now = time.monotonic()
        with self._lock:
            while self._chats:
                oldest = next(iter(self._chats.values()))
                if now - oldest[-1][0] < MAX_AGE:
                    break
                self._chats.popitem(last=False)
            turns = self._chats.setdefault(key, deque(maxlen=MAX_TURNS))
            if any(event_id == event for _, event_id, _, _, _ in turns):
                return
            turns.append((now, event, message, hint, tuple(offered)))
            self._chats.move_to_end(key)
            if len(self._chats) > MAX_CHATS:
                self._chats.popitem(last=False)
