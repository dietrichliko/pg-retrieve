"""Lexical normalisers (docs/spec.md 2.2).

A normaliser maps symbol spellings to one token before the lexical backends see the text.
Built-ins: `none`, the identity, and `physics`, driven by a lexicon (2.3).
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any, Protocol


class NormaliserError(ValueError):
    """An unknown normaliser, or a lexicon it cannot work with."""


class Normaliser(Protocol):
    name: str
    version: str  # changes whenever the output can change (code or lexicon)

    def normalize(self, text: str) -> str: ...

    def split(self, text: str) -> tuple[str, list[str]]:
        """The prose and the symbol tokens, which bypass the stemmer (2.4)."""
        ...


class NormaliserFactory(Protocol):
    uses_lexicon: bool

    def __call__(self, lexicon: dict[str, Any] | None) -> Normaliser: ...


class Identity:
    name = "none"
    version = "1"

    def normalize(self, text: str) -> str:
        return text

    def split(self, text: str) -> tuple[str, list[str]]:
        return text, []


class IdentityFactory:
    uses_lexicon = False

    def __call__(self, lexicon: dict[str, Any] | None) -> Normaliser:
        return Identity()


def _factories() -> dict[str, NormaliserFactory]:
    from pg_retrieve.normalising.physics import PhysicsFactory

    return {"none": IdentityFactory(), "physics": PhysicsFactory()}


FACTORIES: dict[str, NormaliserFactory] = _factories()


def shipped(name: str) -> dict[str, Any]:
    """A data file shipped with the normalisers, such as `physics-lexicon` (2.5, 2.6)."""
    path = resources.files("pg_retrieve.normalising") / "data" / f"{name}.json"
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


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
