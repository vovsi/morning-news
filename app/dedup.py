"""Duplicate news detection across channels.

Channels repost the same news with their own edits: emojis, links, signatures and footers
("Subscribe | Send news"), a reworded sentence, inflected words. So posts are compared by
fuzzy word overlap, not by exact text:

- text is normalized: lowercase, no links/mentions/punctuation/emojis, words cut to a short stem;
- two posts are duplicates when most of the shorter post is found in the longer one —
  by word pairs in order (shingles) or by the set of words;
- a much longer post is never a duplicate of a short one (a roundup quoting a short news
  item keeps its other news);
- forwards of the same original message are duplicates regardless of the text;
- of a group of copies the fullest version is kept;
- borderline pairs (a rewritten or translated story sharing names, numbers and key words)
  are confirmed by the caller, e.g. by asking the LLM.
"""
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

URL_RE = re.compile(r"(?:https?://|www\.|t\.me/)\S+", re.I)
MENTION_RE = re.compile(r"[@#]\w+")
WORD_RE = re.compile(r"[^\W_]+")

STEM_LEN = 5          # "пожары"/"пожаров"/"пожар" -> "пожар"
MIN_WORD_LEN = 3      # short words (prepositions, conjunctions) carry no meaning
MIN_WORDS = 5         # shorter posts are compared only exactly
SHINGLE = 2           # words per shingle
SHINGLE_OVERLAP = 0.5
WORD_OVERLAP = 0.75
MIN_LENGTH_RATIO = 0.35


CANDIDATE_OVERLAP = 0.3   # borderline: worth confirming
CANDIDATE_MIN_COMMON = 3
CANDIDATE_WINDOW_HOURS = 12

BOILERPLATE_SHARE = 0.4   # a word in this share of a channel's posts is its signature/footer
BOILERPLATE_MIN_POSTS = 4


@dataclass(frozen=True)
class Fingerprint:
    posted_at: datetime | None
    source: str
    origin: str
    words: frozenset[str]
    shingles: frozenset[tuple[str, ...]]
    length: int


# Ukrainian and Russian posts of the same news share most stems after folding these letters.
FOLD = str.maketrans({"ё": "е", "є": "е", "э": "е", "і": "и", "ї": "и", "ы": "и", "ґ": "г", "ъ": None, "'": None, "’": None})


def stems(text: str) -> list[str]:
    text = MENTION_RE.sub(" ", URL_RE.sub(" ", (text or "").lower().translate(FOLD)))
    return [w[:STEM_LEN] for w in WORD_RE.findall(text) if len(w) >= MIN_WORD_LEN or w.isdigit()]


def boilerplate(texts: list[str]) -> frozenset[str]:
    """Words repeated in many posts of one channel: its name, signature, "send news" footer."""
    if len(texts) < BOILERPLATE_MIN_POSTS:
        return frozenset()
    counts: dict[str, int] = {}
    for text in texts:
        for word in set(stems(text)):
            counts[word] = counts.get(word, 0) + 1
    return frozenset(w for w, n in counts.items() if n / len(texts) >= BOILERPLATE_SHARE)


def fingerprint(
    text: str,
    source: str = "",
    origin: str = "",
    posted_at: datetime | None = None,
    ignore: frozenset[str] = frozenset(),
) -> Fingerprint:
    """source: channel of the post; origin: id of the original message for forwards (or the post itself)."""
    words = [w for w in stems(text) if w not in ignore]
    shingles = frozenset(tuple(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1))
    return Fingerprint(
        posted_at=posted_at, source=source, origin=origin,
        words=frozenset(words), shingles=shingles, length=len(words),
    )


def _overlap(a: frozenset, b: frozenset) -> float:
    small = min(len(a), len(b))
    return len(a & b) / small if small else 0.0


def is_duplicate(a: Fingerprint, b: Fingerprint) -> bool:
    if a.origin and a.origin == b.origin:
        return True
    if not a.words or not b.words:
        return False
    if min(len(a.words), len(b.words)) < MIN_WORDS or a.source == b.source:
        # A channel's own posts on one story (more photos, updates) are separate posts.
        return a.words == b.words
    if min(a.length, b.length) / max(a.length, b.length) < MIN_LENGTH_RATIO:
        return False
    return _overlap(a.shingles, b.shingles) >= SHINGLE_OVERLAP or _overlap(a.words, b.words) >= WORD_OVERLAP


def is_candidate(a: Fingerprint, b: Fingerprint) -> bool:
    """Not a sure duplicate, but close enough to ask: other channel, same time, shared key words."""
    if a.source == b.source or not a.words or not b.words:
        return False
    if a.posted_at and b.posted_at:
        if abs((a.posted_at - b.posted_at).total_seconds()) > CANDIDATE_WINDOW_HOURS * 3600:
            return False
    return len(a.words & b.words) >= CANDIDATE_MIN_COMMON and _overlap(a.words, b.words) >= CANDIDATE_OVERLAP


async def group_duplicates(
    prints: list[Fingerprint],
    confirm: Callable[[int, int], Awaitable[bool]] | None = None,
) -> dict[int, list[int]]:
    """Map index of each kept post -> indexes of its duplicates.

    Input must be in posting order. Copies are matched against the earliest post of a story;
    the fullest version (most words, earliest on a tie) is kept, so no detail is lost.
    `confirm(kept, candidate)` decides borderline pairs, most similar first; without it they stay separate.
    """
    kept: list[int] = []
    groups: dict[int, list[int]] = {}
    for i, fp in enumerate(prints):
        original = next((k for k in kept if is_duplicate(prints[k], fp)), None)
        if original is None and confirm is not None:
            candidates = sorted(
                (k for k in kept if is_candidate(prints[k], fp)),
                key=lambda k: _overlap(prints[k].words, fp.words),
                reverse=True,
            )
            for k in candidates:
                if await confirm(k, i):
                    original = k
                    break
        if original is None:
            kept.append(i)
            groups[i] = []
        else:
            groups[original].append(i)
    result: dict[int, list[int]] = {}
    for first, copies in groups.items():
        members = [first, *copies]
        best = max(members, key=lambda m: (prints[m].length, -m))
        result[best] = [m for m in members if m != best]
    return dict(sorted(result.items()))
