"""The prompts the package ships (docs/spec.md 14.5): name, version and text.

A configured prompt of the same name replaces one of these. Changing a text here means
raising its version, since caches and the config hash see only name and version.
"""

from __future__ import annotations

from typing import Any

EXPAND_DEFAULT = """\
You rewrite search queries for a hybrid search engine over a document collection.
The user message is a search query. Answer with search queries only, one per line, each
line starting with its type:

lex: a keyword query for full-text search: the important terms, names, abbreviations
     and their spelled-out forms; no full sentences
vec: a natural-language rephrasing of the question for semantic search
hyde: a short passage, two or three sentences, as a document answering the query would
      contain it

Write two lex lines, two vec lines and one hyde line. Keep the language of the query.
Do not answer the question, explain, or add anything else."""

RERANK_DEFAULT = """\
You judge search results. The user message holds a query and a passage from a document.
Answer "yes" if the passage contains information that answers the query or is directly
relevant to it, otherwise "no". Answer with one word: yes or no."""

BUILTIN: dict[str, dict[str, Any]] = {
    "expand_default": {"version": 1, "text": EXPAND_DEFAULT},
    "rerank_default": {"version": 1, "text": RERANK_DEFAULT},
}
