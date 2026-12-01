"""Lexical normalisers (docs/spec.md 2.2).

A normaliser maps symbol spellings to one token before the lexical backends see the text.
The built-in `none` is the identity; `physics` follows with the lexicon port.
"""

from __future__ import annotations

from typing import Any, Protocol


class NormaliserError(ValueError):
    """An unknown normaliser, or a lexicon it cannot work with."""


class Normaliser(Protocol):
    name: str
    version: str  # changes whenever the output can change (code or lexicon)

    def normalize(self, text: str) -> str: ...


class NormaliserFactory(Protocol):
    uses_lexicon: bool

    def __call__(self, lexicon: dict[str, Any] | None) -> Normaliser: ...


class Identity:
    name = "none"
    version = "1"

    def normalize(self, text: str) -> str:
        return text


class IdentityFactory:
    uses_lexicon = False

    def __call__(self, lexicon: dict[str, Any] | None) -> Normaliser:
        return Identity()


FACTORIES: dict[str, NormaliserFactory] = {"none": IdentityFactory()}


def factory(name: str) -> NormaliserFactory:
    try:
        return FACTORIES[name]
    except KeyError:
        built = ", ".join(sorted(FACTORIES))
        raise NormaliserError(f"unknown normaliser {name!r} (available: {built})") from None


def build(name: str, lexicon: dict[str, Any] | None) -> Normaliser:
    """The normaliser an index names, with the lexicon version it pins."""
    f = factory(name)
    if f.uses_lexicon and lexicon is None:
        raise NormaliserError(f"normaliser {name!r} needs a lexicon")
    if not f.uses_lexicon and lexicon is not None:
        raise NormaliserError(f"normaliser {name!r} takes no lexicon")
    return f(lexicon)
