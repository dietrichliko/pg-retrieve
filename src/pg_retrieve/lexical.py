"""The stored lexical data of the `tsvector` backend (docs/spec.md 2.4, 6.3, 12.8).

A chunk's `tsv` has four parts: heading and title with weight A, the body's symbol
tokens with weight C and its prose with weight D. Prose goes through the `english`
configuration; symbol tokens through `simple`, so the stemmer never touches them.
"""

from __future__ import annotations

from typing import Any

from psycopg import sql

from pg_retrieve.normalising import Normaliser

PROSE_CONFIG = "english"
SYMBOL_CONFIG = "simple"


def _part(config: str, param: str, weight: str) -> sql.Composable:
    return sql.SQL("setweight(to_tsvector({}, {}), {})").format(
        sql.Literal(config), sql.Placeholder(param), sql.Literal(weight)
    )


TSV = sql.SQL(" || ").join(
    [
        _part(PROSE_CONFIG, "head_prose", "A"),
        _part(SYMBOL_CONFIG, "head_symbols", "A"),
        _part(SYMBOL_CONFIG, "body_symbols", "C"),
        _part(PROSE_CONFIG, "body_prose", "D"),
    ]
)
"""The tsvector expression, with named placeholders filled by `parts`."""


def parts(norm: Normaliser, head: str, body: str) -> dict[str, Any]:
    """The four texts of TSV for a chunk's heading line and body."""
    head_prose, head_symbols = norm.split(head) if head else ("", [])
    body_prose, body_symbols = norm.split(body)
    return {
        "head_prose": head_prose,
        "head_symbols": " ".join(head_symbols),
        "body_symbols": " ".join(body_symbols),
        "body_prose": body_prose,
    }
