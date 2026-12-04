"""Person names as match keys, `surname|initials` (docs/spec.md 7.3).

    "K. Hamacher", "Hamacher, K.", "Hamacher K", "Klaus Hamacher"   ->  "hamacher|k"
    "J.-P. Dupont"                                                   ->  "dupont|jp"
    "S. van der Meer", "van der Meer, Simon"                         ->  "meer|s"

A filter value matches a stored name when the stored key starts with the filter's key.
"""

from __future__ import annotations

import re
import unicodedata

_SPLIT = re.compile(r"[\s.\-]+")


def _unaccented(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _is_initial(word: str) -> bool:
    """`K.`, `J.-P.`, `K` or `KH`; not `Li` or `Wu`."""
    letters = word.replace(".", "").replace("-", "")
    if not letters:
        return False
    return word.endswith(".") or len(letters) == 1 or (len(letters) <= 3 and letters.isupper())


def _initials(words: list[str]) -> str:
    """First letters of given names; all letters of capitals without dots (`KH`)."""
    out = ""
    for p in (p for w in words for p in _SPLIT.split(w) if p):
        out += p if len(p) <= 3 and p.isupper() else p[0]
    return out.casefold()


def key(name: str) -> str | None:
    """The match key of a name; None when it has no surname."""
    text = _unaccented(name).strip()
    if "," in text:
        surname, _, given_names = text.partition(",")
        last = surname.split()
        return f"{last[-1].casefold()}|{_initials(given_names.split())}" if last else None
    words = text.split()
    if not words:
        return None
    flags = [_is_initial(w) for w in words]
    if all(flags):  # only a lone word without a dot can still be a surname (`KH`, `Li`)
        if len(words) == 1 and not words[0].endswith("."):
            return f"{words[0].casefold()}|"
        return None
    if flags[0]:  # initials first
        n = flags.index(False)
        rest, given = words[n:], words[:n]
    elif flags[-1]:  # initials last
        n = len(flags) - flags[::-1].index(False)
        rest, given = words[:n], words[n:]
    else:  # full names: the last word is the surname
        rest, given = words[-1:], words[:-1]
    return f"{rest[-1].casefold()}|{_initials(given)}"


def keys(names: list[str]) -> list[str]:
    return [k for k in (key(n) for n in names) if k is not None]
