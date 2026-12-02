"""Lines and pages of character offsets in one stored text (docs/spec.md 4.6, 9.2)."""

from __future__ import annotations

import bisect
import re
from collections.abc import Mapping, Sequence


class Positions:
    """Line numbers count the stored file, frontmatter included; pages are never guessed."""

    def __init__(self, text: str, pages: Sequence[Mapping[str, int]] | None) -> None:
        self.length = len(text)
        self.newlines = [m.start() for m in re.finditer("\n", text)]
        self.starts = [p["start"] for p in pages] if pages else []
        self.pages = [p["page"] for p in pages] if pages else []

    @property
    def total_lines(self) -> int:
        """Lines of the text; a final newline does not start another line."""
        n = len(self.newlines) + 1
        return n - 1 if self.newlines and self.newlines[-1] == self.length - 1 else n

    def line(self, offset: int) -> int:
        return bisect.bisect_left(self.newlines, offset) + 1

    def line_start(self, line: int) -> int:
        """The offset where a line (from 1) begins."""
        return 0 if line <= 1 else self.newlines[line - 2] + 1

    def line_end(self, line: int) -> int:
        """The offset after a line's newline, or the end of the text."""
        return self.newlines[line - 1] + 1 if line - 1 < len(self.newlines) else self.length

    def page(self, offset: int) -> int | None:
        i = bisect.bisect_right(self.starts, offset) - 1
        return self.pages[i] if i >= 0 else None

    def page_start(self, page: int) -> int | None:
        """The offset where a page begins, or None when the map has no such page."""
        for p, start in zip(self.pages, self.starts, strict=True):
            if p >= page:
                return start if p == page else None
        return None

    def span(self, start: int, end: int) -> tuple[int, int, int | None, int | None]:
        last = max(start, end - 1)
        p0, p1 = self.page(start), self.page(last)
        if p0 is None or p1 is None:  # unknown pages are never guessed
            p0 = p1 = None
        return self.line(start), self.line(last), p0, p1
