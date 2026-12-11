"""Per-group played-song history for Auto Play (MongoDB, one-hour window)."""
import logging
import re
import time
from difflib import SequenceMatcher

from Aaru.core.mongo import mongodb

LOGGER = logging.getLogger(__name__)
playeddb = mongodb.played_history
_CACHE = {}
TTL = 60 * 60
MAX_HISTORY = 1000

_NOISE = re.compile(
    r"\(.*?\)|\[.*?\]|\b(?:official|video|audio|lyrics?|lyrical|full|hd|4k|hq|music|song|new|"
    r"ft\.?|feat\.?|vevo|topic|remix|rmx|dj|mix|lo ?fi|slowed|reverb|version|cover|"
    r"mashup|\d{4})\b",
    re.IGNORECASE,
)


def _clean(value):
    value = _NOISE.sub(" ", str(value or "").lower())
    value = re.sub(r"[^\w\s]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _seconds(value):
    if isinstance(value, (int, float)):
        return int(value)
    try:
        result = 0
        for part in str(value or "").strip().split(":"):
            result = result * 60 + int(part)
        return result
    except (TypeError, ValueError):
        return 0


def _same_song(a, b):
    if a.get("v") and a.get("v") == b.get("v"):
        return True
    left, right = _clean(a.get("t")), _clean(b.get("t"))
    if not left or not right:
        return False
    da, db = _seconds(a.get("d")), _seconds(b.get("d"))
    diff = abs(da - db) if da and db else None
    ta, tb = set(left.split()), set(right.split())
    shared = ta & tb
    small = min(len(ta), len(tb))
    if small >= 2 and len(shared) == small and (diff is None or diff <= 12 or len(shared) >= 3):
        return True
    if len(shared) >= 3 and len(shared) / small >= 0.6 and (diff is None or diff <= 12):
        return True
    return SequenceMatcher(None, left, right).ratio() >= 0.85 and (diff is None or diff <= 12)


async def _load(chat_id):
    chat_id = int(chat_id)
    now = time.time()
    if chat_id not in _CACHE:
        doc = await playeddb.find_one({"chat_id": chat_id}) or {}
        _CACHE[chat_id] = [
            item for item in doc.get("items", [])
            if isinstance(item, dict) and now - float(item.get("at", 0) or 0) < TTL
        ][-MAX_HISTORY:]
    else:
        _CACHE[chat_id] = [
            item for item in _CACHE[chat_id]
            if now - float(item.get("at", 0) or 0) < TTL
        ]
    return _CACHE[chat_id]


async def is_played(chat_id, videoid=None, title=None, duration=None):
    items = await _load(chat_id)
    candidate = {"v": str(videoid or ""), "t": title or "", "d": _seconds(duration)}
    return any(_same_song(candidate, old) for old in items)


async def add_played(chat_id, videoid=None, title=None, duration=None):
    chat_id = int(chat_id)
    items = await _load(chat_id)
    candidate = {
        "v": str(videoid or ""),
        "t": title or "",
        "d": _seconds(duration),
        "at": time.time(),
    }
    if any(_same_song(candidate, old) for old in items):
        return
    items.append(candidate)
    if len(items) > MAX_HISTORY:
        del items[:-MAX_HISTORY]
    await playeddb.update_one(
        {"chat_id": chat_id},
        {"$set": {"chat_id": chat_id, "items": items}},
        upsert=True,
    )
