"""The ldap source against a real OpenLDAP with TLS (docs/spec.md 1.12).

Needs `eval "$(scripts/test-ldap.sh start)"`; skipped without PGR_TEST_LDAP_URL.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from pg_retrieve.auth import lookups
from pg_retrieve.auth.lookups import GroupLookupError, LdapSource
from pg_retrieve.config import LdapGroups

URL = os.environ.get("PGR_TEST_LDAP_URL")
pytestmark = pytest.mark.skipif(not URL, reason="PGR_TEST_LDAP_URL is not set")


def source(**extra: Any) -> LdapSource:
    cfg = LdapGroups.model_validate(
        {
            "source": "ldap",
            "url": URL,
            "ca_file": os.environ.get("PGR_TEST_LDAP_CA"),
            "user_base_dn": "ou=Users,dc=test,dc=org",
            "user_filter": "(uid={username})",
            "base_dn": "ou=Groups,dc=test,dc=org",
            "prefix": "test:",
            **extra,
        }
    )
    return LdapSource(cfg, None)


def test_anonymous_lookup_over_ldaps() -> None:
    assert asyncio.run(source().lookup("alice")) == {"test:delphi-members", "test:lep-archive"}
    assert asyncio.run(source().lookup("bob")) == {"test:lep-archive", "test:aleph"}
    assert asyncio.run(source().lookup("nobody")) == set()
    assert asyncio.run(source().lookup("*")) == set()


def test_starttls() -> None:
    url = os.environ["PGR_TEST_LDAP_STARTTLS_URL"]
    assert asyncio.run(source(url=url).lookup("alice")) == {
        "test:delphi-members",
        "test:lep-archive",
    }


def test_bind_with_a_password() -> None:
    src = source(bind_dn="cn=admin,dc=test,dc=org")
    src.password = "admin"
    assert asyncio.run(src.lookup("alice")) == {"test:delphi-members", "test:lep-archive"}
    src.password = "wrong"
    with pytest.raises(GroupLookupError):
        asyncio.run(src.lookup("alice"))


def test_untrusted_certificate_is_refused() -> None:
    with pytest.raises(GroupLookupError):
        asyncio.run(source(ca_file=None).lookup("alice"))


def test_paged_search_over_many_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lookups, "PAGE_SIZE", 1)  # every group in a page of its own
    assert asyncio.run(source().lookup("bob")) == {"test:lep-archive", "test:aleph"}
