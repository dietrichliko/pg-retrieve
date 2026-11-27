# pg-retrieve knowledge extension specification

Status: **moved out of scope (2026-11-27).** The wiki layer is the separate package
pg-retrieve-wiki, not an extension in this repository (`docs/spec.md` section 8). This draft is
kept here until it is carried over to the pg-retrieve-wiki repository; where it says "extension",
"in-repo module", `migrations/knowledge/` or `extensions: [knowledge]`, read pg-retrieve-wiki, its
own `wiki` schema and migrations, and the in-process entry point of core 8.2. Its
single-document writes (3) call the core's write API (core 8.5). The write path is
decided in `docs/spec.md` 8.9 (Git is the single writer; edits are merge requests; links
are text and the tables derived), which overrides 3 and 9 where they differ. Open
decisions are in `docs/pg-retrieve-wiki-design-notes.md` section 9.

Original text: this is the specification of the `knowledge` extension: document
writes by agents, typed document elements, typed links with attributes, and embeds. It
serves a knowledge layer such as a wiki that is written by people and agents and quotes
its sources instead of copying them.

The extension is off by default. The search service in `docs/spec.md` (the core) is
complete and deployable without it, and nothing in the core depends on it. References
of the form "core 4.6" point to sections of `docs/spec.md`; plain section numbers point
to this document.

## 1. Purpose and boundary

The core finds and reads documents. A knowledge layer also needs to:

- let agents write documents with optimistic concurrency and recorded provenance (3);
- address typed parts of a document, such as the results of a paper, its authors or a
  quoted passage, so other documents can point at them (4);
- store links between documents as typed relations with attributes, extracted from the
  Markdown or supplied with the document, and resolve them per reader (5, 6, 7);
- render an embedded target into the linking page on read, so a value quoted by many
  pages exists once, in its source document (7).

pg-retrieve holds the mechanism, not the meaning. Element types and link kinds are data
in the knowledge part of a profile (2), as filter fields are in the core profile
(core 7.2) and the physics vocabulary is in a lexicon (core 2.6). The physics types are
in appendix A; a legal profile could declare holdings and parties with no code change.

Interpretation built on top (person identities across documents, concepts, which
analysis supersedes which, links an LLM infers) belongs to the knowledge layer itself,
such as the wiki. Its pages are written in git, ingested as an ordinary collection, and
express that interpretation as typed links to documents and elements. The page id is the
identity of an entity that spans documents; pg-retrieve stores no entity tables.

One service holds many collections with different audiences (core 1). A link can
therefore point to a document the reader can read, to one the service holds but hides
from that reader, or to something outside the service. What is stored about a link is
the same for everyone; what a reader sees is computed per reader (7).

At the scale of the reference corpus (about 3,300 documents, an estimated 100,000
references) PostgreSQL answers backlink and citation-chain queries in milliseconds; a
graph database would add a second store with its own access control for no gain.

## 2. Enabling the extension

- **Config.** `extensions: [knowledge]` enables it. `/info` lists the enabled extensions
  (core 8).
- **Migrations.** Its tables (`elements`, `element_descriptions`, `links`,
  `link_targets`) are in `migrations/knowledge/`, applied after the core migrations and
  only when the extension is enabled. Disabling it leaves the tables in place, unused.
- **Hooks.** It plugs into the core through the hook points of core 8: after a document
  is stored or deleted (extract links, validate elements, re-resolve targets), the
  `outline` contributors (elements, link counts), the `get_document` renderer (embeds),
  and the HTTP routes and MCP tools below.
- **Profile part.** A profile (core 7.2) may carry a `knowledge` part:

  ```
  "knowledge": {
    "link_kinds":    { "<kind>": {"attrs": {...}, "targets": [...]}, ... },  // 5
    "element_types": { "<type>": {...}, ... },                              // 4.2
    "url_templates": { "<scheme>": "https://...{value}" }                   // 7
  }
  ```

  A link kind may also be given as a bare name in a list (`["cites", "see_also"]`),
  which means no declared attributes and any target. The core ignores this part; with
  the extension disabled a profile that has one is still accepted. The built-in
  `generic` profile's knowledge part declares the link kind `links_to` and the element
  types `figure`, `table` and `equation`.
- A change to the knowledge part re-validates and re-extracts elements (4.5) and
  re-resolves links (5) in the background, like the metadata re-derivation of core 7.2.

## 3. Document writes

With the extension enabled, the MCP server (core 4) gains document tools. They are listed
in `tools/list` only when the principal, within its token's ceiling, has `write` on at
least one collection; otherwise the server is read-only for that session. Each call
checks `write` on the target collection. The HTTP API has the same operations under
`/collections/{c}/documents`.

**`put_document`** — create or replace one document.

| Parameter | Type | Meaning |
|---|---|---|
| `collection` | string | target collection |
| `doc_id` | string | optional on create (the server assigns one); required on replace |
| `markdown` | string | the full document, optionally with YAML frontmatter |
| `metadata` | object | optional; merged over the frontmatter |
| `sources` | list | optional ids of documents this one relies on; the server checks they exist and are readable by the caller |
| `version` | string | required on replace: the version the caller last read; a mismatch fails |

**`patch_section`** — replace one section, by number or heading path, with new Markdown
including its heading. Same `version` check. Fits page-by-page work on long documents.

**`delete_document`** — remove one document, with the `version` check.

Behaviour:

- Every write produces a new `version` (a content hash), returned to the caller. A stale
  `version` fails with the current one, so concurrent agents cannot silently overwrite
  each other.
- The document is lexically searchable when the call returns, in every index of the
  collection. Vectors are computed in the background by the server's `openai` embedding
  backend for each index whose model it can reach (core 1.6, the path without a GPU).
  An index whose model is only available to the bulk worker marks the document as
  pending until the worker fills it. `outline` reports per index whether vectors are
  complete.
- Size and rate limits apply per token (`mcp.max_write_chars`, `mcp.writes_per_minute`),
  to keep gateway load bounded.
- Every write is in the audit log (core 1.8), and the document's provenance (core 4.6)
  records the principal, token label and declared `sources`.
- The response returns the extracted links, the unresolved ones and any narrowing
  warnings (6).
- The server instructions (core 4.3) add: read the document's `version` first and pass
  it back; state the sources a written document relies on in its `sources` field.

## 4. Elements

### 4.1 Purpose

A document has parts that other documents want to point at: the results of a paper, its
authors, a passage worth quoting, a figure, a table, an equation. The knowledge part of a
profile declares the element types of a domain, with their fields; the extension stores,
validates, addresses, filters and renders elements of any type the same way.

Elements belong to exactly one document. Anything that spans documents, such as "the
αs(MZ) measurement" as a concept or a person across all their papers, is a page in the
knowledge layer whose typed links to elements are its relations (5).

How the core chunker treats figures, tables and equations is a core matter (core 5) and
does not need this extension. The extension adds element records for them, so they can
be addressed and embedded.

### 4.2 Element types

```
"element_types": {
  "<type>": {
    "fields":    { "<name>": {"type": "...", "required": true}, ... },
    "key":       ["<field>", ...],
    "filter":    ["<field>", ...],
    "source":    "payload" | "extracted:<extractor>",
    "templates": { "inline": "...", "block": "...", "<name>": "..." }
  }
}
```

- **Fields.** Types are `string`, `number`, `int`, `bool`, `string|number` (values such
  as `0.118` or `< 1.5 %`), `keyword`, `keyword[]`, `person` (a name, filtered as in
  core 7.3) and `object` (stored, not checked further).
  Unknown fields are kept and returned but cannot be filtered.
- **Key.** The fields whose values form the element's key (4.4).
- **Filter.** Fields usable in `list_elements` filters, with the semantics of core 7.3
  for their type.
- **Source.** `payload`: elements arrive with the document. `extracted:<name>`: the
  server derives them on every write with a built-in extractor. Built-in extractors are
  `figure`, `table` and `equation`, the same detection the core chunker uses (core 5).
  A type has one source.
- **Templates** render an element when a document embeds it (7). `inline` is required
  and must produce one line; `block` is optional. A template is text with `{field}`
  placeholders; a segment `{? ... }` is dropped when any field inside it is null.
  Always available besides the fields: the element's `text`, `pages` and `lines`, and
  its document's `doc_id`, `title` and `year`.

### 4.3 Element records

```
elements(id, doc_id, type, key, attrs jsonb, text NULL,
         lines NULL, pages NULL, origin, created_at)   -- origin: extracted | payload
         UNIQUE (doc_id, type, key)
element_descriptions(element_id, text, model, created_at, created_by)
```

- `attrs` holds the fields; `text` holds the element's own text where it has one (a
  quotation, a caption, a table in Markdown).
- `lines` locate the element in the stored Markdown, `pages` in the PDF. Payload elements
  may give a `section` (number or heading path) instead of lines; the server then
  resolves it against the outline and stores the section's lines and pages. Pages
  follow the rule of the retrieval design: unknown until page data exists, never guessed.
- For figures, `attrs.asset_ref` points to an image in the configured blob store; images
  are served through pg-retrieve so collection rights apply. For tables,
  `attrs.quality` carries the core chunker's quality flag (core 5).
- Descriptions are optional, may come from several models, and are always marked as
  generated. They arrive by ingest or by a `write` on the document, never from the
  search service itself.

The Markdown keeps extracted elements in place, so reading a document is unchanged.
Payload elements are not chunked: they describe text that is already indexed.

### 4.4 Keys and addressing

- An element's address is `<doc_id>#<type>:<key>`, for example
  `delphi-1995-012-phys-487#result:alpha_s-mz-91.2`. Aliases (core 7.4) work in place of
  the document id (`doi:10.1016/...#result:...`).
- The key is built from the key fields: each value lowercased, runs of characters other
  than letters, digits, `.`, `+` and `-` replaced by `-`, the parts joined by `-`, nulls
  skipped. A payload element may give an explicit `key` instead, which the server
  normalises the same way.
- Keys must be stable across re-ingest and re-extraction, because links use them. A
  profile therefore builds keys from content (quantity and energy, a person's name, a
  printed figure number), never from extraction order. For extracted elements without a
  printed number the key is the ordinal in the document (`table:7`); a payload element
  may likewise mark its key `unstable`. Such keys are flagged in `outline` and in the
  ingest report, and links to them get a warning; selection by attributes (5) is the
  safer way to reach them.
- Two elements of one document with the same type and key are an ingest error that
  names both; the profile or the upstream data has to add a distinguishing field.
- An element address is not a `get_document` selector; elements are read with
  `get_element` (8).

### 4.5 Validation and lifecycle

- Payload elements are checked against their type at ingest and on every write: unknown
  type, missing required field, wrong field type or duplicate key reject the document,
  with the list of problems. There is no separate lint pass.
- Elements are replaced with their document on re-ingest or rewrite, and deleted with
  it. After the replacement, links that target the document's elements are re-resolved
  (5); a removed or re-keyed element shows up as an unresolved link in the response.
- A profile change re-validates and re-extracts elements in the background. Elements
  that no longer validate are listed per collection and kept unchanged until their
  document is re-ingested.

### 4.6 Access

An element is visible exactly when its document is readable. A hidden document's
elements are indistinguishable from elements that do not exist, in addresses, filters,
counts and embeds.

### 4.7 Later

- Generated descriptions for figures, tables and equations, piloted on a sample first.
- Element text in search (result descriptions as their own chunks), if the evaluation
  shows a gain.
- Structured table data (rows and columns) for result tables.

## 5. Links

```
links(id, doc_id, kind, position, lines, pages,
      target_ref,                         -- doc id or scheme:value as written/cited,
                                          -- with #section or #type:key when given
      attrs jsonb,                        -- the link's attributes
      embed bool,                         -- render the target on read (7)
      text NULL,                          -- link label or reference text
      origin, created_at)                 -- origin: extracted | payload
link_targets(link_id, target_doc_id, target_section NULL,
             target_element_id NULL, matched_by)
```

- **Two origins, one table.** `extracted` links come from the Markdown (6), with kind
  `links_to` unless the link names another. `payload` links arrive with the document,
  for example the reference list of a paper, extracted upstream. Every kind must be
  declared in the collection's profile; an unknown kind is an ingest error. Payload links
  are never checked for resolution or rejected for it: they are facts about a source
  document, including its mistakes.
- **Kinds and attributes.** A link kind may declare `attrs` (a field schema as in 4.2)
  and `targets` (`document`, `section` or element types). A link whose attributes do not
  fit its kind, or whose target is of an undeclared target type, is a write error for
  extracted links and an ingest error for payload links. Attributes undeclared by the
  kind are kept and returned.
- **Element targets.** A link reaches an element either by address
  (`doc#result:alpha_s-mz-91.2`, 4.4) or by **selection**: the target is a document and
  the link's attributes name the element type and values of its fields
  (`type=result quantity="alpha_s(MZ)" sqrt_s_gev=91.2`). The attribute names `type`
  and `template` are reserved for this and for rendering; the other selection
  attributes are checked against the element type's fields, not the link kind's. A
  selection resolves only when exactly one element of the target matches; none or
  several make the link unresolved, and the write response lists the candidates.
  Selections are re-evaluated whenever the target changes, so they survive a re-keying
  that keeps the field values.
- **Targets.** `link_targets` holds every document, section or element of the service
  the target reference matches, by id or by alias (core 7.4), in any collection. One
  reference can match several documents. `matched_by` records how. There is no stored
  status: whether a link is resolved depends on the reader (7).
- **Maintenance.** After each ingest, write or delete, and after a profile change, the
  server updates `link_targets` for links whose reference matches the added, changed or
  removed document, aliases or elements, in every collection, so a reference to a
  document ingested later resolves without re-posting. The response of an ingest or write
  that removes targets lists the incoming links that lost them, from documents the
  caller can read.
- Every link keeps its position with line and page provenance, like chunks, and is
  replaced with its document on re-ingest or rewrite.
- pg-retrieve never looks anything up outside itself: the only outbound destination is
  the configured model endpoint. Resolution against external catalogues happens upstream
  of the ingest.

## 6. Page links: extraction and checking

The server extracts edges from the Markdown of every document it stores, on ingest and
on every write (3):

| Form | Example |
|---|---|
| wikilink | `[[delphi-1995-012-phys-487]]`, `[[delphi-1995-012-phys-487|label]]` |
| wikilink to a section | `[[delphi-1995-012-phys-487#4.2]]`, `[[...#Systematic errors]]` |
| wikilink to an element | `[[delphi-1995-012-phys-487#result:alpha_s-mz-91.2]]`, `[[...#figure:3]]` |
| wikilink by alias | `[[doi:10.1016/0370-2693(95)01234-5]]`, `[[report:DELPHI-95-12]]` |
| wikilink to another collection | `[[delphi/notes/delphi-1995-012-phys-487]]` |
| embed | `![[delphi-1995-012-phys-487#result:alpha_s-mz-91.2]]` |
| kind and attributes | `[[ins412345]]{.supersedes}`, `![[ins412345]]{.quotes type=result quantity="alpha_s(mtau)"}` |
| resource URI | `[label](pg-retrieve://delphi/notes/delphi-1995-012-phys-487)` |

- **Attributes** follow a wikilink directly, in the attribute syntax of Pandoc and
  markdown-it-attrs: `.name` sets the kind (at most one), `key=value` and
  `key="quoted value"` set attributes. Values are strings; the kind's schema converts
  them to its field types. The page stays readable Markdown in git and in any viewer.
- **Embeds.** `![[...]]` marks the link as an embed: when the page is read, the target
  is rendered in place (7). The written form contains only the reference, never the
  value, so a number quoted by many pages exists once, in its source document.
- A bare id or alias resolves in the page's own collection first, then in collections
  sharing its prefix (`delphi/*`), then anywhere. Document ids may contain `/`
  (`topics/qcd/alpha-s`); an id in the page's own collection is tried before a
  collection path. Links point to ids or aliases, which do not change; titles are only
  labels, so editing a title breaks nothing.
- A section target is checked against the target's outline (number or heading path); an
  element target against the target's elements.
- Links inside code blocks and inline code are ignored. Ordinary web URLs are not edges.
- **Batches.** Pages posted together in one ingest batch are resolved against each other
  and the stored documents as a whole, so a regenerated wiki whose pages link to each
  other can be posted in any order.
- **Checking before merge.** `POST /collections/{c}/check` takes the same batch as an
  ingest, runs extraction, validation and resolution with the caller's rights, and
  returns the report without storing anything. The ingest CLI exposes it as `--check`,
  so a CI job can run it on a pull request of a git-held wiki. This is resolution against
  the service, not a text lint: it needs no rules beyond the profile.
- **Checking** is a per-collection setting, `links.unresolved`:
  - `flag` (default): the write succeeds, the link is stored without targets, and the
    response lists it as unresolved.
  - `reject`: a write with an unresolved extracted edge fails with the list of broken
    links. Nothing is stored. No broken link can enter the collection, which replaces a
    lint pass.
  Checking uses the writer's own rights: a link whose only targets the writer cannot read
  counts as unresolved for them.
- **Narrowing links.** When a writer links to a document whose collection is readable by
  fewer principals than the page's own collection, the write succeeds and the response
  warns that some readers of the page will see only the reference. The comparison is made
  on grants, so it is approximate when group membership comes from an external provider.
- **Deleting a linked document.** `delete_document` reports the incoming extracted edges
  from documents the deleting principal can read. In a `reject` collection it refuses
  while any exist unless `force` is given; forced or not, those links lose the target.
- Changing `links.unresolved` to `reject` does not touch existing pages; the response
  lists the collection's unresolved links. The change needs `admin`.

## 7. Access and what a reader sees

The status of a link is computed for each reader from the stored targets:

| Stored situation | Reader sees |
|---|---|
| at least one target in a collection the reader can read | `resolved`: the preferred readable target's id, title and section |
| targets exist, none readable by this reader | `external`: the reference as written and the text |
| no target in the service, reference is an alias | `external`: the reference as written and the text |
| no target, reference is not an alias (a bare id or free text) | `unresolved` |

- A hidden target and a document the service does not hold look exactly alike, in the
  status and the fields, and are answered by the same query, so readers cannot probe
  which hidden documents exist. The reference itself is not secret: it is written in the
  linking document, which the reader can read.
- Among several readable targets the preferred one is in the linking document's own
  collection, then in a collection sharing its prefix, then the most recent. The others
  are listed as `also`.
- Incoming links, counts in `outline`, and any later ranking use only links whose
  linking document the reader can read.
- External references can carry a URL for clients, from the profile's `url_templates`
  (`doi: https://doi.org/{value}`). The server builds the string and never fetches it.

**Embeds on read.** With the extension enabled, `get_document` (core 4.4) and the
document resources render embeds by default; `expand: false` returns the stored text
unchanged, for editing. Without the extension, `get_document` always returns the stored
text.

- A `resolved` embed of an element is replaced by the element type's `inline` template,
  or by the template named in the link's `template` attribute. An embed of a document
  or section is replaced by its title and citation; content is never transcluded, so
  embeds do not nest.
- An `external` or `unresolved` embed is replaced by the reference as written, so a
  hidden element and a missing one render the same.
- Rendering never changes line numbers: inline templates produce one line, and citations
  into an expanded read stay valid against the stored file. The response also carries
  `embeds`: per embed its line, kind, attributes, status, target address, the element's
  attrs, the `block` rendering when the type has one, and the citation fields of core
  4.6 for the element's own document. Clients that want a table or a figure use
  `embeds`, not the inline text.
- Chunking and search use the stored text, not the rendered one: a value embedded in a
  wiki page is found through its source document.

## 8. MCP and HTTP

- **`outline`** (core 4.4) additionally lists the document's elements per type (count,
  and for each element the key, an `inline` rendering, lines and pages; long lists
  truncated with their length), and the number of outgoing links per kind and of
  readable incoming links.
- **Tools:**

| Tool | Parameters | Returns |
|---|---|---|
| `list_elements` | `type` (required), `collections`, `filters` (the type's filter fields plus the document filters of core 7.3, prefixed `doc.`), `doc_id`, `limit`, `cursor` | address, attrs, `inline` rendering, document title, lines and pages; this is how a wiki generator finds every αs result in the corpus |
| `get_element` | an element address | attrs, text, renderings, descriptions, lines and pages, the citation fields of core 4.6, and for figures the image as MCP image content |
| `get_links` | `doc_id`, `kind` (optional, list), `status` (optional), `limit`, `cursor` | the document's outgoing links in order: kind, attributes, whether it embeds, text, lines and pages, the status for this reader (7), the preferred readable target and `also`, or the reference with its URL |
| `linked_from` | `doc_id` or an element address, `kind` (optional, list), `limit`, `cursor` | readable documents with links to it or to its elements (citing papers, wiki pages that quote a result), each with the kind, attributes, the target element and the linking lines and pages |

- The document tools of 3.
- The server instructions add: follow links with `get_links` and `linked_from` rather
  than searching for titles; treat external references as leads outside the corpus; in a
  `reject` collection, fix or remove broken links instead of retrying the write.
- HTTP: `/elements?type=...`, `/documents/{id}/elements/{type}:{key}`,
  `/documents/{id}/links`, `/documents/{id}/linked-from`, `/collections/{c}/check` and
  the document write routes of 3.
- Ranking does not use links. Boosting by incoming link count is a possible later option
  for the evaluation, not part of this specification.

## 9. Decisions taken

- The knowledge layer is an optional extension with its own spec, migrations and
  profile part; the core search service is deployable and complete without it, and the
  core has no dependency on it (decided 2026-11-25).
- MCP and HTTP document writes belong to the extension; the core is read plus bulk
  ingest (decided 2026-11-25, moving 4.5 of the earlier spec).
- MCP reads and writes single documents; roles from users and groups, capped by the
  token, decide which (decided 2026-11-17). There are no collection kinds such as source
  or derived.
- Writes use optimistic concurrency with a version hash.
- pg-retrieve holds the element mechanism; element types are profile data (decided
  2026-11-23, replacing the figure/table/equation placeholder and the earlier rule that
  measurements belong only to the knowledge layer).
- Elements belong to one document. Cross-document entities are knowledge-layer pages
  whose identity is their page id; there are no entity tables.
- Keys are derived from content so links survive re-ingest; ordinal keys are allowed for
  extracted elements but flagged as unstable.
- Validation happens at write time against the profile, not in a lint pass.
- Markdown stays the source of truth for pages; page links are derived on every write
  and checked there per collection, instead of by a lint pass.
- The DELPHI wiki stays in git as its written form and is ingested as a collection
  (decided 2026-11-23). Its relations to sources are typed links with attributes, stored
  here; values such as results are embedded on read from their source document, never
  written into the page. A git-held wiki checks a pull request with
  `/collections/{c}/check`.
- Links carry a kind and attributes declared in the profile, can target sections and
  elements, and can embed their target (decided 2026-11-23).
- What is stored about a link is the same for everyone; its status is computed per
  reader, and a hidden target is indistinguishable from one the service does not hold.
- Person identities across documents are not modelled; disambiguation belongs to the
  knowledge layer.
- One service instance; other catalogues and services are external references with
  optional URL templates. No graph database at this scale.

## Appendix A. Scientific profile, knowledge part, and the DELPHI mapping

### A.1 What the DELPHI corpus provides

In addition to the frontmatter and author lists described in core appendix A.1
(measured 2026-11-19 and 2026-11-23):

- Card `measurements`: 15,112 in 3,277 cards, with fields `quantity`, `value` (a string
  such as `0.118` or `< 1.5 %`), `stat`, `syst`, `theo`, `unit`, `sqrt_s_gev`, `method`,
  `section`, `preliminary`, `reliable`. 2,018 of them repeat a `quantity` and
  `sqrt_s_gev` already used in the same card, so these two fields do not identify a
  result. Card `limits`: 3,960, with `quantity`, `bound`, `cl`, `section`. Cards are LLM
  output and are regenerated with new card versions.
- Author names are unique within each document's list in `authors.jsonl` (183,214
  entries, no repeats).
- References exist only as bibliography sections in the Markdown, clean for born-digital
  documents and noisy for scans. Nothing is extracted yet.
- The source documents contain no wikilinks; the wiki pages built from them upstream do.

### A.2 The knowledge part of the `scientific` profile

```
"knowledge": {
  "link_kinds": {
    "links_to": {}, "cites": {}, "erratum_of": {}, "supersedes": {}, "see_also": {},
    "quotes":     {"targets": ["result", "limit", "quotation", "figure", "table", "equation"],
                   "attrs": {"template": {"type": "string"}}},
    "identifies": {"targets": ["author"]}
  },
  "element_types": {
    "result": {
      "source": "payload",
      "fields": {"quantity": {"type": "string", "required": true},
                 "value": {"type": "string|number", "required": true},
                 "stat": {"type": "string|number"}, "syst": {"type": "string|number"},
                 "theo": {"type": "string|number"}, "unit": {"type": "string"},
                 "sqrt_s_gev": {"type": "number"}, "variant": {"type": "string"},
                 "method": {"type": "string"}, "preliminary": {"type": "bool"},
                 "reliable": {"type": "bool"}},
      "key": ["quantity", "sqrt_s_gev", "variant"],
      "filter": ["quantity", "sqrt_s_gev", "preliminary", "reliable"],
      "templates": {"inline": "{quantity} = {value}{? ± {stat} (stat)}{? ± {syst} (syst)}{? ± {theo} (theo)}{? {unit}}{? at √s = {sqrt_s_gev} GeV} [{doc_id}{? p. {pages}}]"}
    },
    "limit": {
      "source": "payload",
      "fields": {"quantity": {"type": "string", "required": true},
                 "bound": {"type": "string", "required": true},
                 "cl": {"type": "number"}, "variant": {"type": "string"}},
      "key": ["quantity", "cl", "variant"],
      "filter": ["quantity"],
      "templates": {"inline": "{quantity} {bound}{? at {cl} CL} [{doc_id}{? p. {pages}}]"}
    },
    "author": {
      "source": "payload",
      "fields": {"name": {"type": "person", "required": true},
                 "position": {"type": "int"}, "role": {"type": "keyword"},
                 "affiliations": {"type": "keyword[]"},
                 "orcid": {"type": "string"}, "inspire": {"type": "string"}},
      "key": ["name"],
      "filter": ["name", "role", "affiliations", "orcid"],
      "templates": {"inline": "{name}{? ({affiliations})}"}
    },
    "quotation": {
      "source": "payload",
      "fields": {"label": {"type": "string", "required": true}},
      "key": ["label"],
      "templates": {"inline": "“{text}” [{doc_id}{? p. {pages}}]"}
    }
  },
  "url_templates": {
    "doi": "https://doi.org/{value}",
    "arxiv": "https://arxiv.org/abs/{value}",
    "inspire": "https://inspirehep.net/literature/{value}"
  }
}
```

The `figure`, `table` and `equation` element types come from the `generic` profile.

### A.3 DELPHI ingest mapping

With the extension enabled, the ingest CLI also posts:

- **References**: once delphi-knowledge-base extracts reference lists (from INSPIRE or
  the bibliography sections), as `payload` links of kind `cites`, with the cited
  identifier as `scheme:value` when known and the raw text always.
- **Results and limits**: the card's `measurements` as `result` elements and its
  `limits` as `limit` elements, with the card's `section` for line and page provenance.
  Where several entries share `quantity` and `sqrt_s_gev`, it sets `variant` to their
  order among those entries and marks their keys `unstable`, until delphi-knowledge-base
  supplies a stable `variant` (for example the method or channel as a short label). Wiki
  pages should reach unstable results by selection
  (`![[doc]]{.quotes type=result quantity=... method=...}`) rather than by key.
- **Authors**: each entry of `authors.jsonl` as an `author` element with its position,
  and supervisors with `role: supervisor`. The `authors` and `supervisors` metadata
  fields (core appendix A) stay as they are for document filters.
- **Quotations** are posted by whoever selects them, with a short `label`, the quoted
  text and its section or lines. None exist yet.

The wiki (`wiki/` in delphi-knowledge-base) is ingested from git as its own collection.
Its pages quote results with `![[...]]{.quotes ...}` instead of copying values, and a
person page links to the person's authorships with `[[doc#author:...]]{.identifies}`.
Converting the existing pages is work for that repository.
