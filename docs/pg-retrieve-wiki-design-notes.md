# pg-retrieve-wiki design notes

Status: planning notes from the design discussion of 2026-11-26. Nothing here is
implemented, and it is not a spec. Decisions that bind pg-retrieve move to
`docs/spec.md` or `docs/spec-knowledge.md` once agreed; section 1 says where each note
stands against them. The first priority remains deploying the current wiki.

## 1. How the notes map onto the specs

The notes propose a separate `pg-retrieve-wiki` package on top of pg-retrieve. The knowledge
extension (`docs/spec-knowledge.md`) already covers much of what the notes put in
pg-retrieve-wiki. The table lists each point as **covered**, **extends** the spec, or
**conflicts** with it.

| Note | Spec | Status |
|---|---|---|
| Stable `doc_id` surviving re-ingest | core 3, CLAUDE.md "Stable document and chunk ids" | covered |
| `doc_version` = content hash | knowledge 3 (`version`) | covered |
| Span addressing independent of chunking (lines, page, figure id) | core 4 (lines, sections, pages), knowledge 4.4 (element keys) | covered |
| Links point to documents and spans, never to chunks | knowledge 5 (`link_targets`) | covered |
| Wiki pages are a writable collection, archive collections read-only | core 1 (roles per collection) | covered |
| Arbitrary metadata per document, indexed | core 7 (profiles, filter fields) | covered |
| Typed links with attributes (property graph) | knowledge 5 (`links.kind`, `attrs`) | covered |
| Results as attributes on links, or first-class rows | knowledge 4 (`result` element) plus selection links | covered by elements; see open question 3 |
| v1: parse `[[wikilinks]]` at ingest into derived links, backlinks, graph expansion | knowledge 6 | covered; graph expansion at query time is **not** in the search pipeline |
| Parseable source refs `[[doc:id#sec3]]` | knowledge 6 (`[[id#section]]`, `[[id#type:key]]`) | covered, other syntax |
| Rendered page read-only; body and links edited by separate tools | knowledge 3, 8 (`put_document`, `patch_section`) | **conflicts**: the spec treats Markdown as the source of truth and derives links from it. The notes' v2 flips this (tables authoritative, text rendered) |
| Wiki structure in a separate `wiki` schema owned by pg-retrieve-wiki, no cross-schema joins | knowledge 2, 5 (tables in pg-retrieve, `migrations/knowledge/`) | **resolved 2026-11-27 for the notes**: links move to pg-retrieve-wiki's own schema; it needs its own per-reader access check (knowledge 7) |
| Node registry with `stub` nodes that become `doc` on ingest, keeping `node_id` | knowledge 5 (`target_ref` resolved later by `link_targets`; `inspire`, `doi` as aliases, core 7.4) | **extends** (equivalent behaviour, no node table): a reference to a document not yet ingested resolves when it arrives. No bibliographic stub holds title and year |
| Link provenance `source` = inspire / llm / manual | knowledge 5 (`origin` = extracted / payload) | **extends**: `origin` does not say who produced a payload link |
| Pinning `to_version` on a link, per-claim staleness | none | **extends**: not in the spec. Plain citations stay unpinned (as in the notes) |
| Staleness flag on citing pages when a source changes | none | **extends**; belongs to the wiki layer |
| Authors: no graph; collaboration papers carry no author list; small papers carry `authors` metadata with INSPIRE/ORCID ids | knowledge appendix A.2, A.3 (every `authors.jsonl` entry becomes an `author` element) | **conflicts**: the DELPHI mapping stores all authors as elements |
| Institutes not modelled | none | covered (nothing in the spec) |
| Reference context (citation marker to span) and intent (`uses_result`, `compares_to`, ...) | knowledge 5 (link `text`, `lines`; kinds are profile data) | covered by mechanism; the vocabulary is profile data |
| Plugins via Python entry points `pg_retrieve_wiki.plugins` | core 8 (hook points), knowledge 2 (profile part) | **extends**: the spec uses profile data, not code plugins |
| Retrieval help from relations: graph expansion, page title as chunk context | none | **extends**: see section 3 |
| Provenance on every generated artifact (model, prompt version, vocabulary version) | knowledge 3 (recorded provenance on writes) | partly covered |

## 2. Layering proposed by the notes

| Layer | Responsibility | Knows about |
|---|---|---|
| pg-retrieve | Document store, hybrid search, MCP server | Documents, chunks, collections; nothing about wikis or domains |
| pg-retrieve-wiki core | Pages, typed links with attributes, rendering, staleness, plugin registry | pg-retrieve's public contract only |
| Domain plugins (e.g. `pg-retrieve-wiki-hep`) | Document types, attribute schemas, edge types, extraction prompts, renderer hooks, SQL views, skill text | One domain's vocabulary |

One PostgreSQL instance (DBOD), one schema per package, each package migrating only its
own schema. pg-retrieve-wiki talks to pg-retrieve through the Python API or MCP. A small
read-only public view is an acceptable compromise.

The reference pg-retrieve contract the notes depend on: stable `doc_id`; `doc_version`
as content hash; span addressing independent of chunking; read and write by id, writes
only to writable collections; arbitrary indexed metadata per document.

## 3. Storage and retrieval

- **Content lives in pg-retrieve**: papers, archive Markdown and wiki pages. pg-retrieve-wiki
  stores structure only (`wiki.pages`, `wiki.links`, optional `wiki.results`).
- **Relations are not chunked or embedded.** They help retrieval by graph expansion at
  query time (follow links from the top hits) and by light chunk context (page title or
  parent topic supplied as plain metadata).
- **What the agent sees**: `wiki_get_page(doc_id)` returns the rendered page with
  relations typed by role and attributes shown next to the link; `search` returns plain
  chunks with `doc_id`; `wiki_links(doc_id)` returns relations only.
- **Edits (superseded 2026-11-28 by `docs/spec.md` 8.9: links are text, edits are merge
  requests)**: body through `wiki_write_body(doc_id, text)` (frontmatter stripped or
  rejected), relations through `wiki_link` and `wiki_unlink`. Rendered text is never
  parsed back into tables. Enforced in the tools, not only in the skill.

Link example:

```
from:  wiki:z-lineshape-summary
to:    doc:delphi-1994-zpole (v a1f3, Table 4)
role:  reports_result
attrs: {quantity: "m_Z", value: 91.187, unc: 0.007, unit: "GeV", method: "lineshape fit"}
```

It renders claim and source together, answers cross-paper questions in plain SQL, and
allows per-claim staleness when a source version changes.

## 4. Attribute schema

- **Core, all documents**: type, topic, experiment or collaboration, main claims as short
  statements with spans.
- **Per-type profiles from a plugin**: detector (quantity, value and uncertainty, unit,
  conditions), measurement (observable, value, stat and syst, √s, luminosity, method),
  theory (observable, order, inputs, validity range, assumptions), algorithm (task, I/O,
  assumptions, complexity, benchmark, baseline). Theory and algorithm papers expose
  mostly typed edges (`assumes`, `extends`, `compares_to`, `supersedes`).
- **Let the schema emerge**: extract freely into JSONB for a few hundred papers, find
  recurring keys per type, normalise, promote to a fixed vocabulary, keep rare keys
  free-form. Version the vocabulary and store plugin and vocabulary version with every
  extraction.

## 5. References, authors, institutes

- **Authors: no author graph for now.** Collaboration papers carry `collaboration` and an
  INSPIRE id, no author list. Small papers (no collaboration, fewer than about 10 to 20
  authors) carry `authors` as metadata with INSPIRE or ORCID ids where available, so
  entity nodes can be added later without re-extraction.
- **Institutes**: not modelled (time-dependent, needs disambiguation).
- **Later, if a use case appears** (expert finding, publication reporting, internal-note
  attribution): a `pg-retrieve-wiki-biblio` plugin with `entities(id, type, name, external_ids)`,
  link endpoints generalised to document or entity, affiliation as an attribute of the
  author-to-paper edge, and an INSPIRE importer.

### Reference model

1. **Identity.** `wiki.nodes(node_id, kind, doc_id, inspire_id, doi, arxiv, title, year)`
   with `kind` = `doc` (in pg-retrieve) or `stub` (bibliographic data only). A stub
   becomes a `doc` on ingest and keeps its `node_id`, so citations stay valid. Matching
   priority: INSPIRE id, DOI, arXiv id.
2. **Plain citation edge.** `links(from_node, to_node, role='cites', source='inspire',
   attrs: {ref_label, raw})`, imported from the INSPIRE references API; the raw string is
   kept for unresolved references. No version pinning: a citation targets the paper.
   `source` is `inspire`, `llm` or `manual`.
3. **Enrichment, later.** Context: Docling keeps citation markers (`[12]`), mapped to the
   reference entry and stored as spans in the citing paper. Intent: an LLM classifies the
   citing sentence (`uses_result`, `uses_method`, `compares_to`, `contradicts`,
   `background`).

Scale: about 50 references per paper, so about 1M edges for 20k papers; index
`(to_node, role)` for "cited by". v1 covers layers 1 and 2 only.

## 6. Plugin interface

Python entry points `pg_retrieve_wiki.plugins`. A plugin declares document types, attribute JSON
Schemas, edge types with allowed attributes, extraction prompts, renderer hooks, optional
SQL views and its part of the editing skill. The paper angle: a general core with a HEP
plugin as worked example, and a second small plugin (legal decisions) to show reuse.

## 7. Editing skill for agents

- Rendered text is a view; body and links are edited by separate tools.
- Relation vocabulary, when to use each role, how to cite spans and figures.
- Workflow: search, read page, edit body, update links, clear the stale flag.
- Staleness: when a source changes, re-check the citing claims and re-pin the version.
- Scope: write only to the `wiki` collection; no deletes without a human check.
- Domain vocabulary injected by plugins.

## 8. Iteration plan

**v1 (fast): static, non-editable wiki.** Generated Markdown with plain `[[wikilinks]]`,
built offline by the current pipeline and ingested as a read-only `wiki` collection.
Tools: `search`, `get_document`, maybe `get_links`. Three cheap choices keep v2 open:
slugs are stable `doc_id`s; `[[links]]` are parsed at ingest into derived links
rebuilt on every ingest (backlinks and graph expansion at once); source references are
parseable, for example `[[doc:delphi-note-91-34#sec3]]`.

**Later.** ~~The source of truth flips to the tables.~~ **Dropped 2026-11-28:** the
Markdown stays authoritative, in Git, and the link tables remain a derived cache
(`docs/spec.md` 8.9). Attributes, plugins, staleness and proposal tools come in without a
flip.

**Stable, protect:** source `doc_id`s and the OCR/extraction output (Docling Markdown and
figures, the expensive step). **Disposable, regenerate per iteration:** summaries, links,
attributes, wiki pages. Record model, prompt version and plugin or vocabulary version on
every generated artifact.

## 9. Open questions

1. ~~Where do links live?~~ **Decided 2026-11-27: in pg-retrieve-wiki, in its own `wiki` schema**,
   so that the core can be deployed as plain hybrid search (`docs/spec.md` section 8).
   pg-retrieve-wiki must check access per reader through the core's rules. The knowledge spec
   moves to the pg-retrieve-wiki repository.
2. ~~Inline placeholders or table-only links.~~ **Decided 2026-11-28:** inline links in
   the Markdown; tables are derived.
3. **`wiki.results` as a separate table, or attributes on links only.** The spec's
   `result` element and selection links are a third option.
4. **Strictness of `attrs`** per type: free JSONB or fixed vocabulary.
5. **Authors.** The DELPHI mapping (knowledge appendix A.3) stores every author as an
   element; the notes say not to. Decide which holds for the DELPHI corpus.
6. **Graph expansion in search.** Whether the core search pipeline gets a hook for
   expanding hits along links, or the wiki layer does it on top.
7. **Link target version pinning and staleness**: not in the knowledge spec.
