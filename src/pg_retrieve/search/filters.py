"""Metadata filters as one SQL predicate on `documents d` (docs/spec.md 7.3, 7.5, 13.2).

    {"year": 1995 | [1995, 1996] | {"from": 1990, "to": 1995},
     "kind": "note" | ["note", "thesis"],
     "topics": "b physics" | [...] | {"any": [...]} | {"all": [...]} | {"max_len": 20},
     "title": "lifetime",
     "authors": "Hamacher K" | [...] | {"any": [...]} | {"all": [...]} | {"max_len": 100},
     "alias": "doi:10.1016/..." | [...]}

A scalar is equality (for list fields: contains), a list is any of its values, an object
names the operation. All filters must hold. Values compare as `fields` stores them (10.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import sql
from psycopg.types.json import Jsonb

from pg_retrieve import persons, profiles

LIST_TYPES = ("keyword[]", "person[]")


class FilterError(ValueError):
    """A filter that is malformed or names an undeclared field."""


@dataclass(frozen=True)
class Predicate:
    sql: sql.Composable  # on `documents d`; TRUE when there are no filters
    active: bool


TRUE = Predicate(sql.SQL("TRUE"), False)


def compile_filters(
    filters: Mapping[str, Any] | None,
    declared: Mapping[str, str],
    scope_profiles: Sequence[dict[str, Any]] = (),
) -> Predicate:
    """`declared`: field name to type, over the profiles of the collections in scope.

    `scope_profiles` normalise `alias` values as a write would (7.4).
    """
    if not filters:
        return TRUE
    parts: list[sql.Composable] = []
    for name, value in filters.items():
        if name == "alias":
            parts.append(_alias(value, scope_profiles))
            continue
        kind = declared.get(name)
        if kind is None:
            raise FilterError(f"{name}: not a declared field of the collections searched")
        parts.append(_field(name, kind, value))
    return Predicate(sql.SQL("(") + sql.SQL(" AND ").join(parts) + sql.SQL(")"), True)


def _values(name: str, kind: str, raw: Any) -> list[str | int]:
    items = raw if isinstance(raw, list) else [raw]
    if not items:
        raise FilterError(f"{name}: an empty list matches nothing")
    out: list[str | int] = []
    for item in items:
        if isinstance(item, dict | list) or item is None:
            raise FilterError(f"{name}: values must be strings or numbers")
        out.append(_value(name, kind, item))
    return out


def _value(name: str, kind: str, item: Any) -> str | int:
    """A filter value as `fields` stores values of this type (10.2)."""
    scalar = {"keyword[]": "keyword", "person[]": "keyword"}.get(kind, kind)
    value, ok = profiles.coerce(scalar, item)
    if not ok:
        raise FilterError(f"{name}: {item!r} is not a valid {kind}")
    return value  # type: ignore[no-any-return]


def _field(name: str, kind: str, value: Any) -> sql.Composable:
    field = sql.SQL("d.fields -> {}").format(sql.Literal(name))
    if isinstance(value, dict):
        return _operations(name, kind, field, value)
    if kind == "person[]":
        return _any_of([_person(name, n) for n in _names(name, value)])
    if kind == "text":
        if not isinstance(value, str):
            raise FilterError(f"{name}: a text filter is one string")
        return sql.SQL("position(lower({}) in lower(d.fields ->> {})) > 0").format(
            sql.Literal(value), sql.Literal(name)
        )
    values = _values(name, kind, value)
    if kind in LIST_TYPES:
        return _contains_any(field, values)
    return sql.SQL("{} = ANY({})").format(field, sql.Literal([Jsonb(v) for v in values]))


def _operations(name: str, kind: str, field: sql.Composable, ops: dict[str, Any]) -> sql.Composable:
    allowed = {"any", "all", "max_len"} if kind in LIST_TYPES else {"from", "to"}
    if kind in ("keyword", "text"):
        allowed = set()
    unknown = sorted(set(ops) - allowed)
    if unknown or not ops:
        what = ", ".join(sorted(allowed)) or "no operations"
        raise FilterError(f"{name}: {kind} takes {what}")
    parts: list[sql.Composable] = []
    if kind == "person[]":
        if "any" in ops:
            parts.append(_any_of([_person(name, n) for n in _names(name, ops["any"])]))
        if "all" in ops:
            parts += [_person(name, n) for n in _names(name, ops["all"])]
        ops = {k: v for k, v in ops.items() if k not in ("any", "all")}
    if "any" in ops:
        parts.append(_contains_any(field, _values(name, kind, ops["any"])))
    if "all" in ops:
        for v in _values(name, kind, ops["all"]):
            parts.append(sql.SQL("{} @> {}").format(field, sql.Literal(Jsonb([v]))))
    if "max_len" in ops:
        n = ops["max_len"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise FilterError(f"{name}: max_len must be a number from 0")
        parts.append(
            sql.SQL("coalesce(jsonb_array_length({}), 0) <= {}").format(field, sql.Literal(n))
        )
    for op, cmp in (("from", ">="), ("to", "<=")):
        if op in ops:
            v = _value(name, kind, ops[op])
            parts.append(sql.SQL("{} " + cmp + " {}").format(field, sql.Literal(Jsonb(v))))
    return sql.SQL("(") + sql.SQL(" AND ").join(parts) + sql.SQL(")")


def _names(name: str, raw: Any) -> list[str]:
    items = raw if isinstance(raw, list) else [raw]
    if not items:
        raise FilterError(f"{name}: an empty list matches nothing")
    if not all(isinstance(i, str) for i in items):
        raise FilterError(f"{name}: person names are strings")
    return items


def _person(name: str, value: str) -> sql.Composable:
    """A stored name of the field whose key starts with the value's key (7.3)."""
    k = persons.key(value)
    if k is None:
        raise FilterError(f"{name}: {value!r} has no surname")
    return sql.SQL(
        "EXISTS (SELECT 1 FROM jsonb_array_elements_text(d.person_keys -> {}) p(k)"
        " WHERE starts_with(p.k, {}))"
    ).format(sql.Literal(name), sql.Literal(k))


def _any_of(tests: list[sql.Composable]) -> sql.Composable:
    return sql.SQL("(") + sql.SQL(" OR ").join(tests) + sql.SQL(")")


def _contains_any(field: sql.Composable, values: list[str | int]) -> sql.Composable:
    tests = [sql.SQL("{} @> {}").format(field, sql.Literal(Jsonb([v]))) for v in values]
    return sql.SQL("(") + sql.SQL(" OR ").join(tests) + sql.SQL(")")


def _alias(value: Any, scope_profiles: Sequence[dict[str, Any]]) -> sql.Composable:
    items = value if isinstance(value, list) else [value]
    pairs: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, str) or ":" not in item:
            raise FilterError("alias: values are scheme:value strings")
        scheme, _, v = item.partition(":")
        pairs.add((scheme, v.strip()))
        for profile in scope_profiles:  # each profile's normalisation of the scheme
            pairs |= profiles.payload_aliases(profile, [item]).aliases
    if not pairs:
        raise FilterError("alias: an empty list matches nothing")
    return sql.SQL(
        "EXISTS (SELECT 1 FROM document_aliases a WHERE a.document_id = d.id"
        " AND (a.scheme, a.value) IN (SELECT * FROM unnest({}::text[], {}::text[])))"
    ).format(sql.Literal([s for s, _ in sorted(pairs)]), sql.Literal([v for _, v in sorted(pairs)]))
