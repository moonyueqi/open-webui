"""Incremental search for start/end tags in streamed text.

A streamed reply is checked for reasoning / solution / code-interpreter tags
on every chunk. Searching the whole accumulated text each time makes the work
grow with the square of the reply length, so a long reply streams slower and
slower. TagScanner remembers how far each output item has already been
searched and only looks at what arrived since, while returning exactly what a
search over the whole text would.

That equivalence relies on an item's text only growing between calls; text
that got shorter is searched from the start again.
"""

import re
from functools import lru_cache
from typing import Hashable, Optional


def start_tag_pattern(start_tag: str) -> str:
    """Regex for a start tag. An angle-bracket tag may carry attributes."""
    if start_tag.startswith("<") and start_tag.endswith(">"):
        return rf"<{re.escape(start_tag[1:-1])}(\s.*?)?>"
    return re.escape(start_tag)


def _is_angle_tag(start_tag: str) -> bool:
    return start_tag.startswith("<") and start_tag.endswith(">")


@lru_cache(maxsize=64)
def _compiled_start_tag(start_tag: str) -> re.Pattern:
    return re.compile(start_tag_pattern(start_tag))


class TagScanner:
    """Per-stream search state, keyed by whatever identifies the text being
    scanned (the caller uses the output item's id and the tag kind). A key of
    None is never remembered, so such text is searched in full every time."""

    # How much of the end of the searched text is kept to recognise it later
    _TAIL_LENGTH = 16

    def __init__(self):
        # key -> (length of text already searched without finding a tag,
        # the end of that text)
        self._scanned: dict[Hashable, tuple[int, str]] = {}
        # key -> (length examined, earliest position an unfinished
        # angle-bracket tag could start at, or -1)
        self._open_tags: dict[Hashable, tuple[int, int]] = {}

    def _scanned_length(self, key: Optional[Hashable], text: str) -> int:
        if key is None or key not in self._scanned:
            return 0

        scanned, tail = self._scanned[key]
        # Only trust the saved position if the text still continues the one
        # that was searched; otherwise it was rewritten and nothing carries over.
        if scanned <= len(text) and text.endswith(tail, 0, scanned):
            return scanned

        self.clear(key)
        return 0

    def _save(self, key: Optional[Hashable], text: str) -> None:
        if key is not None:
            self._scanned[key] = (len(text), text[-self._TAIL_LENGTH :])

    def clear(self, key: Optional[Hashable]) -> None:
        self._scanned.pop(key, None)
        self._open_tags.pop(key, None)

    def _open_tag_start(
        self, key: Hashable, text: str, scanned: int, tags: list[tuple[str, str]]
    ) -> int:
        """Earliest position in text[:scanned] where an angle-bracket tag
        that is still missing its closing '>' could begin, or -1.

        Such a tag cannot contain '>' and cannot run past a line break, so
        only what follows the last of those matters. The one exception is a
        line break directly after the tag name, which the pattern accepts as
        the whitespace before the attributes.
        """
        examined, start = self._open_tags.get(key, (0, -1))
        if examined > scanned:
            examined, start = 0, -1

        if examined < scanned:
            boundary = max(
                text.rfind(">", examined, scanned),
                text.rfind("\n", examined, scanned),
            )
            if boundary != -1:
                # Whatever was open before the boundary can no longer match
                start = text.find("<", boundary + 1, scanned)
                if text[boundary] == "\n":
                    for start_tag, _ in tags:
                        if not _is_angle_tag(start_tag):
                            continue
                        opening = start_tag[:-1]
                        if text.endswith(opening, 0, boundary):
                            candidate = boundary - len(opening)
                            if start == -1 or candidate < start:
                                start = candidate
            elif start == -1:
                start = text.find("<", examined, scanned)

            self._open_tags[key] = (scanned, start)

        return start

    def find_start_tag(
        self, key: Optional[Hashable], text: str, tags: list[tuple[str, str]]
    ) -> Optional[tuple[re.Match, str, str]]:
        """Find the first of `tags` (in the order given) that occurs in text.

        Returns (match, start_tag, end_tag) with match positions relative to
        the whole text, or None. A hit forgets the key's state, since the
        caller cuts the text at the tag.
        """
        scanned = self._scanned_length(key, text)
        search_start = 0

        if scanned:
            # A tag without attributes can straddle the old end of the text
            # by at most its own length.
            longest = max((len(start_tag) for start_tag, _ in tags), default=1)
            search_start = max(0, scanned - longest + 1)

            if any(_is_angle_tag(start_tag) for start_tag, _ in tags):
                open_tag_start = self._open_tag_start(key, text, scanned, tags)
                if open_tag_start != -1:
                    search_start = min(search_start, open_tag_start)

        for start_tag, end_tag in tags:
            match = _compiled_start_tag(start_tag).search(text, search_start)
            if match:
                self.clear(key)
                return match, start_tag, end_tag

        self._save(key, text)
        return None

    def has_end_tag(self, key: Optional[Hashable], text: str, end_tag: str) -> bool:
        """Whether end_tag occurs in text. A hit forgets the key's state."""
        scanned = self._scanned_length(key, text)
        search_start = max(0, scanned - max(len(end_tag), 1) + 1)

        if text.find(end_tag, search_start) != -1:
            self.clear(key)
            return True

        self._save(key, text)
        return False
