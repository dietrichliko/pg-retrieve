-- Core schema (docs/spec.md 1.9, 2.6, 6.3, 7, 9.2, 9.4).
-- Runs with search_path = <database.schema>, public; never names the schema.
-- Per-index vector tables chunk_vectors_<index_id> are created by the service (9.2).

-- Access control (1.9) ----------------------------------------------------------

CREATE TABLE principals (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject       text NOT NULL UNIQUE,
    issuer        text,
    username      text,         -- for group lookups (1.12)
    display_name  text,
    email         text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    signed_in_at  timestamptz,  -- last OIDC sign-in (1.12)
    disabled      boolean NOT NULL DEFAULT false
);

CREATE TABLE principal_groups (
    principal_id  bigint NOT NULL REFERENCES principals ON DELETE CASCADE,
    group_name    text NOT NULL,
    source        text NOT NULL,
    confirmed_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (principal_id, group_name, source)
);

CREATE TABLE tokens (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    principal_id        bigint NOT NULL REFERENCES principals ON DELETE CASCADE,
    hash                bytea NOT NULL UNIQUE,
    label               text NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz,
    last_used_at        timestamptz,
    role_ceiling        text CHECK (role_ceiling IN ('read', 'write', 'admin')),
    collection_pattern  text,
    revoked_at          timestamptz
);

CREATE TABLE group_members (
    group_name    text NOT NULL,
    principal_id  bigint NOT NULL REFERENCES principals ON DELETE CASCADE,
    PRIMARY KEY (group_name, principal_id)
);

CREATE TABLE grants (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_kind        text NOT NULL CHECK (subject_kind IN ('principal', 'group')),
    subject             text NOT NULL,
    collection_pattern  text NOT NULL,
    role                text NOT NULL CHECK (role IN ('read', 'write', 'admin')),
    granted_by          bigint REFERENCES principals,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (subject_kind, subject, collection_pattern)
);

-- Kept when principals are disabled; no foreign keys, so it outlives what it names.
CREATE TABLE audit (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at            timestamptz NOT NULL DEFAULT now(),
    principal_id  bigint,
    action        text NOT NULL,
    collection    text,
    object_id     text,
    outcome       text NOT NULL,
    detail        jsonb
);
CREATE INDEX audit_at ON audit (at);

-- Collections, lexicons, profiles, indexes (1.9, 2.6, 3.2, 7.2) ---------------------

CREATE TABLE collections (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name              text NOT NULL UNIQUE
        CHECK (name ~ '^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$'),
    description       text NOT NULL DEFAULT '',
    profile_id        bigint,           -- references profiles, added below
    default_index_id  bigint,           -- references indexes, added below
    created_at        timestamptz NOT NULL DEFAULT now()
);

-- collection_id NULL is service scope; NULLS NOT DISTINCT keeps service names unique.
CREATE TABLE lexicons (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection_id  bigint REFERENCES collections ON DELETE CASCADE,
    name           text NOT NULL,
    version        integer NOT NULL CHECK (version > 0),
    hash           text NOT NULL,
    body           jsonb NOT NULL,
    created_by     bigint REFERENCES principals,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (collection_id, name, version)
);

CREATE TABLE profiles (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection_id  bigint REFERENCES collections ON DELETE CASCADE,
    name           text NOT NULL,
    version        integer NOT NULL CHECK (version > 0),
    hash           text NOT NULL,
    body           jsonb NOT NULL,
    created_by     bigint REFERENCES principals,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (collection_id, name, version)
);

ALTER TABLE collections
    ADD CONSTRAINT collections_profile_fk FOREIGN KEY (profile_id) REFERENCES profiles;

CREATE TABLE indexes (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection_id       bigint NOT NULL REFERENCES collections ON DELETE CASCADE,
    name                text NOT NULL CHECK (name ~ '^[A-Za-z0-9][A-Za-z0-9._-]*$'),
    chunker             text NOT NULL,
    chunker_version     text NOT NULL,
    chunker_options     jsonb NOT NULL DEFAULT '{}',
    embed_model         text,           -- NULL: lexical only
    embed_fingerprint   jsonb,
    embed_dim           integer CHECK (embed_dim > 0),
    normaliser          text NOT NULL,
    normaliser_version  text NOT NULL,
    lexicon_id          bigint REFERENCES lexicons ON DELETE RESTRICT,
    lexical_backend     text NOT NULL CHECK (lexical_backend IN ('tsvector', 'pg_textsearch')),
    status              text NOT NULL DEFAULT 'building'
        CHECK (status IN ('building', 'ready', 'retired')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, name),
    CHECK ((embed_model IS NULL) = (embed_dim IS NULL)),
    CHECK ((embed_model IS NULL) = (embed_fingerprint IS NULL))
);

ALTER TABLE collections
    ADD CONSTRAINT collections_default_index_fk
    FOREIGN KEY (default_index_id) REFERENCES indexes;

-- Documents (9.2, 7.3, 7.4) -------------------------------------------------------

CREATE TABLE documents (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection_id  bigint NOT NULL REFERENCES collections ON DELETE CASCADE,
    doc_id         text NOT NULL CHECK (doc_id ~ '^[A-Za-z0-9._:-]+$'),
    title          text NOT NULL DEFAULT '',
    text           text NOT NULL,
    frontmatter    jsonb NOT NULL DEFAULT '{}',
    metadata       jsonb NOT NULL DEFAULT '{}',
    fields         jsonb NOT NULL DEFAULT '{}',   -- derived filter values (9.4)
    person_keys    jsonb NOT NULL DEFAULT '{}',   -- person[] field -> name keys (7.3)
    given_aliases  text[] NOT NULL DEFAULT '{}',  -- the payload's aliases, for re-deriving (7.2)
    version        text NOT NULL CHECK (version ~ '^[0-9a-f]{64}$'),
    metadata_hash  text NOT NULL CHECK (metadata_hash ~ '^[0-9a-f]{64}$'),
    source         jsonb,
    pages          jsonb,
    n_lines        integer NOT NULL,
    n_chars        integer NOT NULL,
    n_pages        integer,
    outline        jsonb NOT NULL DEFAULT '[]',   -- the heading tree (4.9)
    origin         text NOT NULL CHECK (origin IN ('ingest', 'api')),
    created_by     bigint REFERENCES principals,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_by     bigint REFERENCES principals,
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, doc_id)
);
CREATE INDEX documents_metadata ON documents USING gin (metadata jsonb_path_ops);
CREATE INDEX documents_fields ON documents USING gin (fields jsonb_path_ops);

-- collection_id is repeated so aliases are unique per collection (7.4).
CREATE TABLE document_aliases (
    document_id    bigint NOT NULL REFERENCES documents ON DELETE CASCADE,
    collection_id  bigint NOT NULL REFERENCES collections ON DELETE CASCADE,
    scheme         text NOT NULL,
    value          text NOT NULL,
    UNIQUE (collection_id, scheme, value)
);
CREATE INDEX document_aliases_document ON document_aliases (document_id);
CREATE INDEX document_aliases_lookup ON document_aliases (scheme, value);

-- version: the document version this index serves (NULL until the first is served, 9.3).
-- state, error, n_chunks: progress of the document's current version (10.3, 10.4).
-- queued, attempts, lease_until: the embedding queue (10.3); lease_until is a claim
-- or a retry delay.
CREATE TABLE document_index_state (
    document_id  bigint NOT NULL REFERENCES documents ON DELETE CASCADE,
    index_id     bigint NOT NULL REFERENCES indexes ON DELETE CASCADE,
    version      text,
    state        text NOT NULL CHECK (state IN ('pending', 'lexical', 'ready', 'failed')),
    error        text,
    queued       boolean NOT NULL DEFAULT false,
    attempts     integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until  timestamptz,
    n_chunks     integer CHECK (n_chunks >= 0),
    truncated    integer NOT NULL DEFAULT 0 CHECK (truncated >= 0),  -- 12.8
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, index_id)
);
CREATE INDEX document_index_state_index ON document_index_state (index_id, state);
CREATE INDEX document_index_state_queue ON document_index_state (updated_at)
    WHERE queued;

-- Chunks of all indexes (9.2, 6.3) --------------------------------------------------

CREATE TABLE chunks (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    index_id      bigint NOT NULL REFERENCES indexes ON DELETE CASCADE,
    document_id   bigint NOT NULL REFERENCES documents ON DELETE CASCADE,
    doc_version   text NOT NULL,
    seq           integer NOT NULL CHECK (seq >= 0),
    chunk_id      text NOT NULL,
    part          text NOT NULL CHECK (part IN ('text', 'table')),
    text          text NOT NULL,
    heading_path  text[] NOT NULL DEFAULT '{}',
    char_start    integer NOT NULL,
    char_end      integer NOT NULL,
    line_start    integer NOT NULL,
    line_end      integer NOT NULL,
    page_start    integer,
    page_end      integer,
    tokens        integer,
    tsv           tsvector,
    lex_len       integer,
    UNIQUE (index_id, chunk_id),
    UNIQUE (index_id, document_id, doc_version, seq),
    CHECK (char_start <= char_end),
    CHECK (line_start <= line_end),
    CHECK ((page_start IS NULL) = (page_end IS NULL))
);
CREATE INDEX chunks_document ON chunks (document_id);
CREATE INDEX chunks_tsv ON chunks USING gin (index_id, tsv);

CREATE TABLE lex_term_stats (
    index_id  bigint NOT NULL REFERENCES indexes ON DELETE CASCADE,
    lexeme    text NOT NULL,
    df        integer NOT NULL,
    PRIMARY KEY (index_id, lexeme)
);

CREATE TABLE lex_index_stats (
    index_id      bigint PRIMARY KEY REFERENCES indexes ON DELETE CASCADE,
    n_chunks      integer NOT NULL,
    avg_len       double precision NOT NULL,
    refreshed_at  timestamptz NOT NULL DEFAULT now(),
    basis         text NOT NULL  -- what the refresh saw, to detect changes (6.5)
);

-- Outlives the chunks and documents it names (11.4).
CREATE TABLE chunk_history (
    index_id       bigint NOT NULL REFERENCES indexes ON DELETE CASCADE,
    chunk_id       text NOT NULL,
    collection_id  bigint NOT NULL REFERENCES collections ON DELETE CASCADE,
    doc_id         text NOT NULL,
    version        text NOT NULL,
    line_start     integer NOT NULL,
    line_end       integer NOT NULL,
    superseded_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (index_id, chunk_id)
);
CREATE INDEX chunk_history_superseded ON chunk_history (superseded_at);

-- Change feed (10.6) ----------------------------------------------------------------

CREATE TABLE document_changes (
    seq            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection_id  bigint NOT NULL REFERENCES collections ON DELETE CASCADE,
    doc_id         text NOT NULL,
    version        text,
    op             text NOT NULL CHECK (op IN ('put', 'delete')),
    at             timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX document_changes_collection ON document_changes (collection_id, seq);
CREATE INDEX document_changes_at ON document_changes (at);
