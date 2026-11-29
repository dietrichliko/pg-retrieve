"""Database access for principals, tokens, groups, grants and audit (docs/spec.md 1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from pg_retrieve.auth.model import (
    Caller,
    Grant,
    Role,
    listed_admin,
    looks_like_token,
    new_token,
    token_hash,
)
from pg_retrieve.config import AuthConfig, StaticGroups

LAST_USED_RESOLUTION = timedelta(minutes=1)


class AuthError(ValueError):
    """A request to change principals, tokens or grants that the rules forbid."""


# groups (1.4: the static source) -------------------------------------------------------


@dataclass(frozen=True)
class StaticSource:
    """Memberships from `group_members` and the optional YAML file, with the prefix."""

    prefix: str
    file_members: dict[str, frozenset[str]]  # subject -> group names without prefix

    @classmethod
    def from_config(cls, auth: AuthConfig) -> StaticSource | None:
        static = [g for g in auth.groups if isinstance(g, StaticGroups)]
        if not static:
            return None
        members: dict[str, set[str]] = {}
        if auth.static_file:
            data = yaml.safe_load(Path(auth.static_file).read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                raise ValueError(f"{auth.static_file}: expected a mapping of group to members")
            for group, subjects in data.items():
                for subject in subjects or []:
                    members.setdefault(str(subject), set()).add(str(group))
        return cls(static[0].prefix, {k: frozenset(v) for k, v in members.items()})

    async def groups(self, conn: AsyncConnection[Any], principal_id: int, subject: str) -> set[str]:
        cur = await conn.execute(
            "SELECT group_name FROM group_members WHERE principal_id = %s", (principal_id,)
        )
        names = {str(r[0]) for r in await cur.fetchall()} | self.file_members.get(subject, set())
        return {self.prefix + n for n in names}


# authentication (1.3, 1.7) -------------------------------------------------------------


async def authenticate(
    conn: AsyncConnection[Any],
    token: str,
    auth: AuthConfig,
    static: StaticSource | None,
) -> Caller | None:
    """The caller behind a pg-retrieve token, or None when the token is not valid."""
    if not looks_like_token(token):
        return None
    cur = await conn.execute(
        "SELECT t.id, t.label, t.role_ceiling, t.collection_pattern, t.last_used_at,"
        "       p.id, p.subject"
        "  FROM tokens t JOIN principals p ON p.id = t.principal_id"
        " WHERE t.hash = %s AND t.revoked_at IS NULL AND NOT p.disabled"
        "   AND (t.expires_at IS NULL OR t.expires_at > now())",
        (token_hash(token),),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    token_id, label, ceiling, pattern, last_used, principal_id, subject = row
    now = datetime.now(UTC)
    if last_used is None or now - last_used > LAST_USED_RESOLUTION:
        await conn.execute("UPDATE tokens SET last_used_at = now() WHERE id = %s", (token_id,))
    groups = await static.groups(conn, principal_id, subject) if static else set()
    return Caller(
        principal_id=principal_id,
        subject=subject,
        groups=frozenset(groups),
        token_id=token_id,
        token_label=label,
        role_ceiling=Role.parse(ceiling) if ceiling else None,
        collection_pattern=pattern,
        listed_admin=listed_admin(subject, groups, auth.admins),
    )


# collections and rights (1.5) ----------------------------------------------------------


@dataclass(frozen=True)
class Collection:
    id: int
    name: str
    description: str
    created_at: datetime
    profile: str | None = None  # name@version


COLLECTION_SELECT = (
    "SELECT c.id, c.name, c.description, c.created_at, p.name || '@' || p.version"
    " FROM collections c LEFT JOIN profiles p ON p.id = c.profile_id"
)


async def grants_of(conn: AsyncConnection[Any], caller: Caller) -> list[Grant]:
    """The grants that can reach the caller."""
    cur = await conn.execute(
        "SELECT id, subject_kind, subject, collection_pattern, role FROM grants"
        " WHERE (subject_kind = 'principal' AND subject = %s)"
        "    OR (subject_kind = 'group' AND subject = ANY(%s))",
        (caller.subject, list(caller.groups)),
    )
    return [Grant(i, k, s, p, Role.parse(r)) for i, k, s, p, r in await cur.fetchall()]


async def visible_collections(
    conn: AsyncConnection[Any], caller: Caller
) -> dict[str, tuple[Collection, Role]]:
    """Every collection the caller can read, with the caller's role on it."""
    grants = await grants_of(conn, caller)
    cur = await conn.execute(COLLECTION_SELECT + " ORDER BY c.name")
    out: dict[str, tuple[Collection, Role]] = {}
    for row in await cur.fetchall():
        coll = Collection(*row)
        role = caller.role_on(coll.name, grants)
        if role is not None:
            out[coll.name] = (coll, role)
    return out


# principals, tokens and members (1.7) --------------------------------------------------


async def create_principal(
    conn: AsyncConnection[Any],
    subject: str,
    display_name: str | None = None,
    email: str | None = None,
) -> int:
    cur = await conn.execute(
        "INSERT INTO principals (subject, display_name, email) VALUES (%s, %s, %s)"
        " ON CONFLICT (subject) DO NOTHING RETURNING id",
        (subject, display_name, email),
    )
    row = await cur.fetchone()
    if row is None:
        raise AuthError(f"principal {subject!r} exists")
    return int(row[0])


async def principal_id(conn: AsyncConnection[Any], subject: str) -> int:
    cur = await conn.execute("SELECT id FROM principals WHERE subject = %s", (subject,))
    row = await cur.fetchone()
    if row is None:
        raise AuthError(f"no principal {subject!r}")
    return int(row[0])


async def set_disabled(conn: AsyncConnection[Any], subject: str, disabled: bool) -> None:
    pid = await principal_id(conn, subject)
    await conn.execute("UPDATE principals SET disabled = %s WHERE id = %s", (disabled, pid))


@dataclass(frozen=True)
class NewToken:
    id: int
    token: str
    expires_at: datetime


async def create_token(
    conn: AsyncConnection[Any],
    principal: int,
    label: str,
    auth: AuthConfig,
    *,
    expires_in_days: int | None = None,
    role_ceiling: Role | None = None,
    collection_pattern: str | None = None,
) -> NewToken:
    days = auth.token_default_days if expires_in_days is None else expires_in_days
    if not 1 <= days <= auth.token_max_days:
        raise AuthError(f"expiry must be between 1 and {auth.token_max_days} days")
    token = new_token()
    expires = datetime.now(UTC) + timedelta(days=days)
    cur = await conn.execute(
        "INSERT INTO tokens (principal_id, hash, label, expires_at, role_ceiling,"
        " collection_pattern) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            principal,
            token_hash(token),
            label,
            expires,
            str(role_ceiling) if role_ceiling else None,
            collection_pattern,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return NewToken(int(row[0]), token, expires)


async def list_tokens(conn: AsyncConnection[Any], principal: int) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, label, created_at, expires_at, last_used_at, role_ceiling,"
            " collection_pattern, revoked_at FROM tokens WHERE principal_id = %s ORDER BY id",
            (principal,),
        )
        return list(await cur.fetchall())


async def revoke_token(conn: AsyncConnection[Any], principal: int, token_id: int) -> bool:
    cur = await conn.execute(
        "UPDATE tokens SET revoked_at = now()"
        " WHERE id = %s AND principal_id = %s AND revoked_at IS NULL RETURNING id",
        (token_id, principal),
    )
    return await cur.fetchone() is not None


async def add_member(conn: AsyncConnection[Any], group: str, subject: str) -> None:
    pid = await principal_id(conn, subject)
    await conn.execute(
        "INSERT INTO group_members (group_name, principal_id) VALUES (%s, %s)"
        " ON CONFLICT DO NOTHING",
        (group, pid),
    )


async def remove_member(conn: AsyncConnection[Any], group: str, subject: str) -> bool:
    pid = await principal_id(conn, subject)
    cur = await conn.execute(
        "DELETE FROM group_members WHERE group_name = %s AND principal_id = %s RETURNING 1",
        (group, pid),
    )
    return await cur.fetchone() is not None


# grants ---------------------------------------------------------------------------------


async def put_grant(
    conn: AsyncConnection[Any],
    subject_kind: str,
    subject: str,
    pattern: str,
    role: Role,
    granted_by: int | None,
) -> Grant:
    """Create a grant, or change the role of the one with the same subject and pattern."""
    cur = await conn.execute(
        "INSERT INTO grants (subject_kind, subject, collection_pattern, role, granted_by)"
        " VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (subject_kind, subject, collection_pattern)"
        " DO UPDATE SET role = EXCLUDED.role, granted_by = EXCLUDED.granted_by"
        " RETURNING id",
        (subject_kind, subject, pattern, str(role), granted_by),
    )
    row = await cur.fetchone()
    assert row is not None
    return Grant(int(row[0]), subject_kind, subject, pattern, role)


async def list_grants(conn: AsyncConnection[Any]) -> list[Grant]:
    cur = await conn.execute(
        "SELECT id, subject_kind, subject, collection_pattern, role FROM grants ORDER BY id"
    )
    return [Grant(i, k, s, p, Role.parse(r)) for i, k, s, p, r in await cur.fetchall()]


async def delete_grant(conn: AsyncConnection[Any], grant_id: int) -> Grant | None:
    cur = await conn.execute(
        "DELETE FROM grants WHERE id = %s"
        " RETURNING id, subject_kind, subject, collection_pattern, role",
        (grant_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    i, k, s, p, r = row
    return Grant(i, k, s, p, Role.parse(r))


# audit (1.8) ------------------------------------------------------------------------------


async def audit(
    conn: AsyncConnection[Any],
    principal: int | None,
    action: str,
    outcome: str,
    *,
    collection: str | None = None,
    object_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        "INSERT INTO audit (principal_id, action, collection, object_id, outcome, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (principal, action, collection, object_id, outcome, Jsonb(detail) if detail else None),
    )
