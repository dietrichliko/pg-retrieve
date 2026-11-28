# AMALDI chat agent: design notes

Status: planning notes from the discussion of 2026-11-27. Not a spec, and mostly **not
part of the core**: the agent loop and the output guard belong to the general package
`pg-retrieve-agent`, the chat frontend to `pg-retrieve-chat` (split on 2026-11-29, spec
8.6), both configured for DELPHI by `pg-retrieve-delphi`; only the public site is
DELPHI-specific. Where the text below says "agent loop", read `pg-retrieve-agent`; where
it says "frontend" or "AMALDI application", read `pg-retrieve-chat`. They are kept here until that repository exists,
because they set requirements on the core and on `pg-retrieve-delphi` (`docs/spec.md`
section 8.6). Section 1 says which requirement lands where.

## 1. What this asks of pg-retrieve and its packages

| Note | Lands in | Status |
|---|---|---|
| Index and embeddings are a rebuildable cache; Git is the source of truth | core, `pg-retrieve-delphi` | already the design (CLAUDE.md "Assume embeddings can be recreated"). The ingestion chain reads from the Git checkout and must be re-runnable from scratch |
| Text as Markdown plus sidecar JSON with provenance, in a private GitLab repository (private with explicit members or an e-group, not "internal") | `pg-retrieve-delphi` | new input for its ingestion chain, next to the EOS tree of `docs/corpus.md`. Resolves part of the todo "Ingest source": a Git checkout is a fourth option beside EOS mount, copy and upload. Check the sidecar format against `docs/corpus.md` |
| Search over named collections (papers, notes, theses, wiki) with year and topic filters | core | covered (collections, spec 1; filters, spec 7) |
| `fetch(chunk_id)`: exact re-read by stable id | core | covered by `get_chunk` and stable chunk ids; the agent must be able to re-fetch the same ids without searching again |
| Clickable citations to a PDF page or table | core, `pg-retrieve-delphi` | needs page provenance, which is open (CLAUDE.md "Page markers"). Original PDFs stay on CERN storage, referenced from the sidecar |
| Wiki browsing: `read_wiki(path)`, `list_links(path)` | pg-retrieve-wiki | outside the core; `list_links` is pg-retrieve-wiki's `get_links` |
| `pin(chunk_id)`, context clearing, stubs with exact facts | AMALDI agent loop | not pg-retrieve. It needs only stable chunk ids and a stable way to name a fact's source |
| `inspire(query)` NL-to-SPIRES tool | AMALDI agent loop | not pg-retrieve, which never looks anything up outside itself (CLAUDE.md "Licensing") |
| Per-collection descriptions in the system prompt | AMALDI agent loop | covered: a collection has a `description` and `list_collections` returns it (spec 1, 4) |
| `rights: cc-by / cc0 / publisher / unknown` in the sidecar | `pg-retrieve-delphi` profile | a metadata field declared in the DELPHI profile (spec 7), returned with hits and usable as a filter. The core does not interpret it |
| Output guard (n-gram overlap, truncate verbatim runs over about 20 to 25 words) | AMALDI agent loop | **out of scope for the core**, which already excludes licensing enforcement (CLAUDE.md). Needs the licence field on every hit and the chunk text, both of which the core returns |
| Public Quartz site from GitLab Pages CI | AMALDI repository | outside pg-retrieve |
| Evaluation (multi-hop DELPHI questions, full context against lag-by-one clearing and pointer re-fetch) | the evaluation repository | not here (CLAUDE.md "Evaluation lives in a separate repo"). The per-request stage switches and `/info` already serve it |

## 2. Brief as received

### Context

- AMALDI is the DELPHI knowledge base (papers, DELPHI Notes, theses, talks) for humans and
  AI agents.
- Text corpus: Markdown plus sidecar JSON (provenance) in a private CERN GitLab repository.
- Retrieval backend: pg-retrieve (hybrid BM25 and dense, PostgreSQL with pgvector on
  DBOD). Index and embeddings are a rebuildable cache; Git is the source of truth.
- Original PDFs and scans: CERN storage (EOS, Open Data portal), referenced from sidecars.

### Model

- GLM-5.3-Flash as deployed by CERN: 1M context, tool calling, hybrid sparse and linear
  attention. Unverified here; check with the `probe-model-endpoint` skill before it goes
  to `docs/cern-infrastructure.md`.
- A large context means no tight-budget compaction, but: test exact-number recall at large
  context (needle tests on real DELPHI tables, 50K against 800K), and CERN prefix caching
  reportedly works poorly, so every turn re-prefills; keep the context lean.

### Own frontend (no Open WebUI)

- Needed: CERN SSO (OIDC proxy on PaaS), conversation persistence in PostgreSQL, a
  streaming UI with Markdown and LaTeX, visible tool calls, clickable citations.
- Not needed: Python execution, pipelines, an admin or model marketplace.
- Agent loop: PydanticAI. The tools are also exposed as an MCP server, reusable from
  Claude Code and others.

### Agent tools (keep the set small)

- `search(collection, query, filters)`, `read_wiki(path)`, `list_links(path)`,
  `fetch(chunk_id)`, `pin(chunk_id)`, optionally `inspire(query)`.
- The system prompt describes each collection: content, period, quality (for example
  "OCR noise").
- Strategy: vector search for an entry point, then browse wiki links, then read raw chunks.

### Context management (harness-driven, deterministic)

- Turn N: retrieve and answer with full chunks. Turn N+1: keep them (the user may object
  or ask for detail). Turn N+2: replace them with stubs: document id, page or table, chunk
  ids, plus the exact facts used (value, stat and syst, energy, period), extracted
  deterministically from the answer's citations and not from model summaries.
- Later objections: re-fetch the same chunk ids, do not re-run the search.
- Pinned chunks are never cleared.

### Licensing and copyright

- Sidecar field `rights` (the licence of the document, not of the program): `cc-by`, `cc0`, `publisher` or `unknown`.
- Journal papers: full text only in the private repository and index; RAG use under the
  EU text-and-data-mining exception (section 42h UrhG, DSM Directive Art. 3 for research
  organisations); no public redistribution.
- DELPHI public Notes: aim for a formal release (for example CC-BY) via the Data
  Preservation Board. Private Notes are excluded.
- Theses: per-item or author consent. Own wiki text: CC-BY 4.0.
- Output guard in code, not only in the prompt: n-gram overlap between answer and source
  chunks; truncate or replace verbatim runs above about 20 to 25 words from non-open
  sources. The prompt also says: paraphrase, quote restricted sources only briefly with
  citation and DOI link.

### Public Quartz site (GitLab Pages CI)

- Built from a filtered subset only. Open-licensed sources get a full page; restricted
  sources get a generated stub page (not a redirect, to keep backlinks and the graph):
  title, authors, year, journal, report number, links (DOI, arXiv, CDS, INSPIRE), own
  summary and key results with provenance, backlinks, and the abstract from arXiv
  metadata (CC0).

### Evaluation idea

- MBI AI Physics Bench: multi-hop DELPHI questions; compare full context, lag-by-one
  clearing and pointer re-fetch at different context sizes.

## 3. Open points for this repository

1. The licence values and TDM argument constrain the "only the configured model endpoint"
   rule only if text leaves CERN; the gateway is on-premises, so they do not change it.
   Confirm with the Data Preservation Board when the licence field is filled.
2. Where the AMALDI application lives (frontend, agent loop, Quartz build): probably a
   separate repository next to `pg-retrieve-delphi`. Not decided.
3. Whether the agent's `pin` and stub facts need a stable fact id from the core or from
   pg-retrieve-wiki elements (`result` with a key); not needed for a first version.
