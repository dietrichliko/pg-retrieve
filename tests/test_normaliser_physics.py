"""The `physics` normaliser: parity with the original, cases, split, lexicon (docs/spec.md 2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pg_retrieve import normalising
from pg_retrieve.normalising import NormaliserError, cases
from pg_retrieve.normalising.physics import Physics

LEXICON = normalising.shipped("physics-lexicon")
CASES = normalising.shipped("physics-cases")
PARITY = json.loads((Path(__file__).parent / "fixtures" / "physics-parity.json").read_text())


@pytest.fixture(scope="module")
def norm() -> Physics:
    return Physics(LEXICON)


@pytest.mark.parametrize(("text", "expected"), PARITY)
def test_parity_with_searchnorm_mjs(norm: Physics, text: str, expected: str) -> None:
    """Outputs of the original `normalizeDocument`, generated with Node (fixture)."""
    assert norm.normalize(text) == expected


def test_the_shipped_cases_pass(norm: Physics) -> None:
    assert cases.python_failures(norm, CASES) == []


def test_version_follows_the_lexicon() -> None:
    a, b = Physics(LEXICON), Physics({**LEXICON, "units": ["GeV"]})
    assert a.version.startswith("physics-1-")
    assert len(a.version) == len("physics-1-") + 12
    assert a.version != b.version
    assert Physics(json.loads(json.dumps(LEXICON))).version == a.version


def test_split(norm: Physics) -> None:
    prose, symbols = norm.split("the Z° peak at √s = 91.2 GeV with $\\alpha_s$")
    assert symbols == ["z0", "sqrtsx", "alphasx"]
    assert prose.split() == ["the", "peak", "at", "=", "91.2", "GeV", "with"]
    # a lone Greek letter stays a word, not a symbol
    assert norm.split("α decay") == ("alpha decay", [])
    text = "a line with αs\nand $Z^0$ here\n\nlast √s line"
    assert norm.split(text)[0].count("\n") == text.count("\n")


def test_aliases() -> None:
    lex: dict[str, Any] = {
        **LEXICON,
        "aliases": {
            "alphasx": ["strong coupling constant", "strong coupling"],
            "sqrtsx": ["/centre[- ]of[- ]mass energy/"],
        },
    }
    norm = Physics(lex)
    prose, symbols = norm.split("The Strong  Coupling Constant at the centre-of-mass energy")
    assert symbols == ["alphasx", "sqrtsx"]
    assert prose.split() == ["The", "at", "the"]
    assert norm.split("strong coupling")[1] == ["alphasx"]
    assert norm.split("strongcoupling")[1] == []  # word boundaries


def test_unusable_lexicons() -> None:
    with pytest.raises(NormaliserError):
        Physics({"aliases": {"x": ["/(/"]}})
    with pytest.raises(NormaliserError):
        normalising.build("physics", None)
    with pytest.raises(NormaliserError):
        normalising.build("none", LEXICON)


def test_cases_shape() -> None:
    assert cases.shape_problems({"same": [["a"]], "has": [["t", ["x"]]], "keep": ["k"]}) == []
    assert cases.shape_problems({"same": "x", "extra": 1}) == [
        "unknown section 'extra'",
        "same: must be a list of lists of strings",
    ]
