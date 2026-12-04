"""Person names as match keys (docs/spec.md 7.3)."""

from __future__ import annotations

import pytest

from pg_retrieve.persons import key, keys


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("K. Hamacher", "hamacher|k"),
        ("Hamacher, K.", "hamacher|k"),
        ("Hamacher K", "hamacher|k"),
        ("Klaus Hamacher", "hamacher|k"),
        ("hamacher", "hamacher|"),
        ("Hamacher KH", "hamacher|kh"),
        ("Hamacher, K.H.", "hamacher|kh"),
        ("Klaus Hans Hamacher", "hamacher|kh"),
        ("J.-P. Dupont", "dupont|jp"),
        ("S. van der Meer", "meer|s"),
        ("van der Meer, Simon", "meer|s"),
        ("Müller, Jörg", "muller|j"),
        ("MÜLLER J", "muller|j"),
        ("K. Li", "li|k"),
        ("Li K", "li|k"),
        ("Wu", "wu|"),
        ("K.", None),
        ("", None),
        (", K.", None),
    ],
)
def test_key(name: str, want: str | None) -> None:
    assert key(name) == want


def test_filter_keys_are_prefixes_of_stored_keys() -> None:
    stored = key("K. H. Hamacher")
    assert stored == "hamacher|kh"
    for query in ("Hamacher", "Hamacher K", "Hamacher, K.H.", "hamächer"):
        q = key(query)
        assert q is not None
        assert stored.startswith(q), query
    q = key("Hamacher J")
    assert q is not None
    assert not stored.startswith(q)
    assert keys(["A. One", "K.", "Two, B."]) == ["one|a", "two|b"]
