from __future__ import annotations

import pytest

from pg_retrieve.auth.model import (
    Caller,
    Grant,
    Role,
    listed_admin,
    looks_like_token,
    matches,
    new_token,
    token_hash,
    valid_collection_name,
    valid_pattern,
)


def caller(
    subject: str = "ann",
    groups: tuple[str, ...] = (),
    ceiling: Role | None = None,
    pattern: str | None = None,
    admin: bool = False,
) -> Caller:
    return Caller(1, subject, frozenset(groups), 1, "t", ceiling, pattern, admin)


def test_tokens() -> None:
    t = new_token()
    assert looks_like_token(t)
    assert len(t) == 47
    assert new_token() != t
    assert len(token_hash(t)) == 32
    assert not looks_like_token("pgr_short")
    assert not looks_like_token("eyJhbGciOi.x.y")


@pytest.mark.parametrize(
    ("pattern", "name", "expected"),
    [
        ("delphi/notes", "delphi/notes", True),
        ("delphi/notes", "delphi/notes2", False),
        ("delphi/*", "delphi/notes", True),
        ("delphi/*", "delphi/a/b", True),
        ("delphi/*", "delphi", False),
        ("delphi/*", "delphi2/notes", False),
    ],
)
def test_patterns(pattern: str, name: str, expected: bool) -> None:
    assert matches(pattern, name) is expected


def test_pattern_and_name_syntax() -> None:
    assert valid_pattern("delphi/*")
    assert valid_pattern("delphi/notes")
    assert not valid_pattern("*")
    assert not valid_pattern("delphi*")
    assert valid_collection_name("mbi/research")
    assert not valid_collection_name("mbi/grants")
    assert not valid_collection_name("documents")


def test_highest_grant_wins() -> None:
    grants = [
        Grant(1, "group", "local:staff", "delphi/*", Role.READ),
        Grant(2, "principal", "ann", "delphi/notes", Role.WRITE),
        Grant(3, "principal", "bob", "delphi/notes", Role.ADMIN),
    ]
    ann = caller(groups=("local:staff",))
    assert ann.role_on("delphi/notes", grants) is Role.WRITE
    assert ann.role_on("delphi/theses", grants) is Role.READ
    assert ann.role_on("mbi/research", grants) is None


def test_ceiling_and_pattern_restrict() -> None:
    grants = [Grant(1, "principal", "ann", "delphi/*", Role.ADMIN)]
    capped = caller(ceiling=Role.READ)
    assert capped.role_on("delphi/notes", grants) is Role.READ
    narrowed = caller(pattern="delphi/notes")
    assert narrowed.role_on("delphi/notes", grants) is Role.ADMIN
    assert narrowed.role_on("delphi/theses", grants) is None


def test_service_admin_only_without_restrictions() -> None:
    assert caller(admin=True).service_admin
    assert caller(admin=True).role_on("anything", []) is Role.ADMIN
    agent = caller(admin=True, ceiling=Role.READ)
    assert not agent.service_admin
    assert agent.role_on("anything", []) is None  # no grant, and no admin powers
    scoped = caller(admin=True, pattern="delphi/*")
    assert not scoped.service_admin


def test_admin_list_names_subjects_or_groups() -> None:
    assert listed_admin("root", [], ["root"])
    assert listed_admin("ann", ["local:ops"], ["local:ops"])
    assert not listed_admin("ann", ["local:staff"], ["local:ops"])
