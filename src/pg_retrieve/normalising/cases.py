"""Cases files for normalisers: in Python and against the database tokeniser (2.5).

    {"same": [["αs", "α_s", ...], ...],      every spelling gives the same tokens
     "has":  [["text", ["tok", ...]], ...],   the tokens appear
     "keep": ["text", ...]}                   the text comes out unchanged

The database check builds each text's tsvector exactly as chunks are stored (6.3), so it
shows what the stemmer and the tokeniser make of the normaliser's output.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from psycopg import AsyncConnection, sql

from pg_retrieve import lexical
from pg_retrieve.normalising import Normaliser

_TOKEN = re.compile(r"[^\W_]+")


def tokens(text: str) -> set[str]:
    """Lowercase runs of letters and digits."""
    return set(_TOKEN.findall(text.lower()))


def shape_problems(cases: Any) -> list[str]:
    if not isinstance(cases, dict):
        return ["the cases must be a JSON object"]
    problems = [f"unknown section {k!r}" for k in cases if k not in ("same", "has", "keep")]
    same, has, keep = cases.get("same", []), cases.get("has", []), cases.get("keep", [])
    if not (isinstance(same, list) and all(_strs(g) for g in same)):
        problems.append("same: must be a list of lists of strings")
    if not (
        isinstance(has, list)
        and all(isinstance(h, list) and len(h) == 2 and isinstance(h[0], str) and _strs(h[1])
                for h in has)
    ):  # fmt: skip
        problems.append("has: must be a list of [text, [tokens]]")
    if not _strs(keep):
        problems.append("keep: must be a list of strings")
    return problems


def _strs(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def python_failures(norm: Normaliser, cases: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for group in cases.get("same", []):
        ref = tokens(norm.normalize(group[0]))
        if not ref:
            out.append(f"same: {group[0]!r} gives no tokens")
        for s in group[1:]:
            got = tokens(norm.normalize(s))
            if got != ref:
                out.append(f"same: {s!r} gives {sorted(got)}, {group[0]!r} gives {sorted(ref)}")
    for text, expected in cases.get("has", []):
        got = tokens(norm.normalize(text))
        missing = sorted({t for e in expected for t in tokens(e)} - got)
        if missing:
            out.append(f"has: {text!r} lacks {missing} (got {sorted(got)})")
    for text in cases.get("keep", []):
        if _nfkc(norm.normalize(text)) != _nfkc(text):
            out.append(f"keep: {text!r} became {norm.normalize(text)!r}")
    return out


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


async def _lexemes(conn: AsyncConnection[Any], norm: Normaliser, text: str) -> set[str]:
    cur = await conn.execute(
        sql.SQL("SELECT array(SELECT lexeme FROM unnest({}))").format(lexical.TSV),
        lexical.parts(norm, "", text),
    )
    row = await cur.fetchone()
    return set(row[0]) if row else set()


async def database_failures(
    conn: AsyncConnection[Any], norm: Normaliser, cases: dict[str, Any]
) -> list[str]:
    """`same` and `has` against the stored form: spellings meet on equal lexemes."""
    out: list[str] = []
    for group in cases.get("same", []):
        ref = await _lexemes(conn, norm, group[0])
        for s in group[1:]:
            got = await _lexemes(conn, norm, s)
            if got != ref:
                out.append(
                    f"same (database): {s!r} gives {sorted(got)}, {group[0]!r} gives {sorted(ref)}"
                )
    for text, expected in cases.get("has", []):
        got = await _lexemes(conn, norm, text)
        for e in expected:
            # a symbol is stored unstemmed; a word as the english stemmer has it
            cur = await conn.execute(
                "SELECT array(SELECT lexeme FROM unnest(to_tsvector(%s, %s)))",
                (lexical.PROSE_CONFIG, e),
            )
            row = await cur.fetchone()
            stems = set(row[0]) if row else set()
            if e not in got and not stems <= got:  # a stopword has no lexeme at all
                out.append(f"has (database): {text!r} lacks {e!r} (got {sorted(got)})")
    return out
