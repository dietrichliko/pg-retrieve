# Design review, 2026-11-27: scenario walk-through

Status: review notes, not a spec. Pass 1 (consistency of the documents) produced
`docs/spec.md` section 8.8, items 1 to 7. This is pass 2: five scenarios walked through
the packages (core, pg-retrieve-wiki, pg-retrieve-chat, `pg-retrieve-delphi`,
`pg-retrieve-mbi`) to see whether each only needs the core's public contract (spec 8.5).
Findings with a **G** need a decision. Those in the contract are repeated in spec 8.8.

## S1. Plain hybrid search, nothing else installed

Core only: ingest through the API, `search`, `outline`, `get_document`, `get_chunk`, the
`generic` profile (`title`, `tags`, `date`).

- Works as specified, provided the unwritten sections exist: documents and chunks data
  model, ingest, search pipeline, HTTP API, configuration. Nothing in the packages is
  needed.
- **G1.** The core has no way to ingest without writing its own chunker call: the ingest
  CLI is a client with the shared chunker. A user with only a folder of Markdown needs a
  one-command path (`pg-retrieve ingest <dir>`), which is the server-side whole-document
  put of 8.8 item 1. Same gap, seen from the simplest user.

## S2. A DELPHI question through chat, with citations

User asks; the agent searches, browses wiki pages, reads chunks and cites a PDF page.

- Search hits return chunk id, document id, title, collection, heading path, lines, pages,
  a snippet and scores (4.4). The chat package also needs, per hit:
  - **G2.** document metadata, at least the licence and the source URL of the PDF. Today
    only `outline` returns metadata, so the output guard and the clickable citation would
    need one extra call per hit. Proposal: a `fields` parameter on `search` and
    `get_chunk` that names profile fields to return, and a profile field class
    "returned" for the licence and the source URL.
  - **G3.** the full chunk text. Hits carry a snippet, so every cited chunk needs a
    `get_chunk` call. Proposal: `text: "snippet" | "full"` on `search`.
- **G4.** Re-fetching "the same chunk ids" on a later turn fails after a re-ingest that
  changed the document, because chunk ids derive from the content hash (3.4). The error
  must say that the chunk was superseded and return the current `version` and, if
  possible, the chunk covering the same lines. The chat stub should also store document
  id, `version` and lines, not only the chunk id.
- **G5.** Page-level citations stay `null` until page markers exist (8.8 item 7). Chat
  must show "page unknown" rather than hide the citation.
- **G6. Identity.** The chat server acts for a signed-in user. Which token does it send?
  Options: forward the user's OIDC access token (the audience must accept it, spec 1.3);
  exchange it for a short-lived pg-retrieve token with the user's roles; or use a service
  token and filter in chat (rejected: it bypasses per-collection rights). The second is
  the likely one; it needs a token-exchange endpoint in 1.3, not written.
- Wiki browsing (`read_wiki`, `list_links`): `read_wiki` is `get_document` on the wiki
  collection; `list_links` is a pg-retrieve-wiki tool. If pg-retrieve-wiki runs as a
  separate client, the chat package talks to two MCP servers; in-process, to one.
  The chat package must work with both, and tool names must not collide.
- **G7. Endpoint check.** Restricted journal papers reach the language model through chat.
  CLAUDE.md allows only the on-premises gateway. Confirm that the CERN GLM deployment
  named in the AMALDI brief is that gateway and not another service; do not record it in
  `docs/cern-infrastructure.md` until probed.

## S3. A new DELPHI document ingested, links re-resolved, a wiki page edited

`pg-retrieve-delphi` reads the Git checkout, maps sidecars to metadata, chunks and posts.

- Content-hash idempotency and the manifest diff cover new and changed documents (1.6).
- **G8. Deletions.** The manifest diff only posts differences. A document removed from
  Git stays in the index. Needs a mirror mode: `DELETE` for ids absent from the manifest
  within a collection, with `admin` or `write`, and a dry run.
- **G9. Two writers for one collection (important). Decided 2026-11-28: option 1, see spec 8.9.** The wiki is meant to stay in Git as
  its written form and is ingested (knowledge 9). Agents also write pages through
  `put_document` (knowledge 3). A later CI ingest from Git overwrites the agent's edit, or
  fails the version check. The design needs one of:
  1. agent edits go to Git (a merge request) and reach the index only through ingest;
  2. the database is authoritative for the wiki collection and Git is an export;
  3. the collection is split: written pages in the database, curated pages in Git.
  This decides the whole write path; the first option keeps Git as the source of truth,
  as the AMALDI brief says, and needs no write API in the core for the wiki. Decide
  before section 3 of the knowledge spec is built.
- Re-resolution of links when a target arrives: in-process packages use `after_store`;
  a separate client needs the change feed (8.8 item 4). Full-corpus ingest at the
  reference scale (3,277 documents) is small enough for a poll.
- Embedding path: bulk through the GPU worker, small updates through server embedding.
  Both must use the same chunker version, or the fingerprint check rejects the batch.
  Server-side chunking (8.8 item 1) must use the shared chunker library, not a copy.

## S4. A restricted-licence chunk reaches the output guard

- The licence of the document is the profile field `rights` declared by `pg-retrieve-delphi`, `unknown` by default
  (the guard treats unknown as restricted).
- Needs G2 and G3: licence on every hit and the full chunk text.
- The guard compares the answer with the chunks the agent saw in the same conversation, in
  the chat package. The core only guarantees that the text it returns is the stored text,
  and that `get_document` with embeds rendered (pg-retrieve-wiki) keeps line numbers.
- **G10.** Embeds bring text from a restricted source into a page that is itself open
  (CC-BY wiki text embedding a value from a publisher paper). Is a value an embedded
  quotation? Probably not for numbers, but an embed of a table or passage is. The embed
  renderer should return the embedded document's licence with the rendered text, and the
  guard should treat it as a source. Decide when the embeds are specified.
- Out of scope for the core, as CLAUDE.md says: enforcement.

## S5. An MBI deployment sharing the service

- Collections with separate profiles, grants and indexes work (1, 3, 7). A second
  normaliser or lexicon is pinned per index (2).
- **G11.** What is in `pg-retrieve-mbi`'s source? The core assumes documents with text,
  headings, lines and pages. A record-oriented information system (people, projects,
  publications) may not have headings or pages, so the citation fields would be mostly
  empty, and chunking would be one chunk per record or per field group. Ask what MBI
  contains before deciding whether the chunker needs a "record" mode or MBI should render
  records to Markdown first (cheaper, and consistent with the rest).
- **G12.** Query expansion and the server instructions are service-wide. DELPHI needs
  physics wording; MBI needs institute wording. Proposal: the expansion prompt and a
  block of server instructions are properties of the collection (or its profile), and
  `search` over several collections with different ones falls back to no expansion or to
  the default. Section 4.3 already allows per-deployment additions; per-collection
  needs saying.
- **G13.** Group sources are chosen by config for the whole service (1.4). If DELPHI uses
  CERN e-groups and MBI another directory, both must be configured at once. Check that
  1.4 allows several providers together, with principal names that do not collide.
- Both packages use the same chat package; branding, system prompt and licence policy
  come from each deployment package.

## Summary

Blocking for the first implementation: the unwritten ingest and write sections (G1, 8.8
item 1) and the decision about two writers (G9). Cheap and worth deciding soon: returned
profile fields and full text on search (G2, G3), the superseded-chunk error (G4) and
deletions (G8). Wait for facts: G6 (token exchange), G7 (endpoint), G11 (MBI content).
