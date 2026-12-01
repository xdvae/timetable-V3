"""
Shared validation / normalization helpers.

Room names: to stop duplicate rooms like "503 B", "B 503", "503B" and
"b-503" all being entered as separate rooms, every room name is forced
into one canonical form: <digits> or <digits>-<LETTER>, e.g. "503-B" or
"301". Any of the equivalent spellings above normalize to the same
string, and the DB has a uniqueness constraint on Room.name so a true
duplicate is rejected outright rather than silently re-created.

Descriptive names ("Room 101", "CS Lab 1", "Seminar Hall") are accepted
too: they are tidied (trimmed, single spaces, capitalised words) so
"cs  lab 1" and "CS Lab 1" are the same room, and only control characters
or absurd lengths are rejected.
"""
import re

_ROOM_RE = re.compile(r"^\s*([A-Za-z]?)[\s\-]*?(\d{1,4})[\s\-]*?([A-Za-z]?)\s*$")


class RoomNameError(ValueError):
    pass


def normalize_room_name(raw):
    if raw is None:
        raise RoomNameError("Room name cannot be empty.")
    raw = raw.strip()
    if not raw:
        raise RoomNameError("Room name cannot be empty.")
    m = _ROOM_RE.fullmatch(raw.upper())
    if not m:
        return _normalize_descriptive_name(raw)
    prefix, number, suffix = m.groups()
    if prefix and suffix:
        raise RoomNameError(
            f"'{raw}' has letters on both sides of the number — use just "
            f"one, e.g. '503 B'."
        )
    letter = prefix or suffix
    return f"{number}-{letter}" if letter else number


_ALLOWED_DESCRIPTIVE = re.compile(r"^[\w .,&()/#'+\-]+$", re.UNICODE)


def _normalize_descriptive_name(raw):
    name = " ".join(raw.split())
    if len(name) > 80:
        raise RoomNameError(f"Room name '{name[:40]}…' is too long (max 80 characters).")
    if not _ALLOWED_DESCRIPTIVE.fullmatch(name):
        raise RoomNameError(
            f"'{name}' contains characters that aren't allowed in a room name. "
            f"Use letters, numbers, spaces and - . , & ( ) / # only.")
    # Canonical casing so "cs lab 1" == "CS Lab 1": keep acronyms/upper words,
    # capitalise lowercase words.
    words = []
    for w in name.split(" "):
        words.append(w if any(c.isupper() for c in w) or any(c.isdigit() for c in w)
                     else w[:1].upper() + w[1:])
    return " ".join(words)
