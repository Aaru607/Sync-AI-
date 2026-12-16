CREATE TABLE companies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE credentials (
    id TEXT PRIMARY KEY,
    token_sha256 TEXT NOT NULL UNIQUE,
    company_id TEXT NOT NULL REFERENCES companies (id),
    role TEXT NOT NULL CHECK (role IN ('feed', 'reader_operations', 'reader_finance')),
    label TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE events (
    company_id TEXT NOT NULL REFERENCES companies (id),
    event_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    revision BIGINT NOT NULL CHECK (revision > 0),
    payload_canonical TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'stale', 'duplicate_revision')),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, event_id)
);

CREATE TABLE document_revisions (
    company_id TEXT NOT NULL REFERENCES companies (id),
    document_id TEXT NOT NULL,
    revision BIGINT NOT NULL CHECK (revision > 0),
    operation TEXT NOT NULL CHECK (operation IN ('upsert', 'withdraw')),
    supplier TEXT,
    visibility TEXT CHECK (visibility IN ('operations', 'finance')),
    excerpt TEXT,
    business_hash TEXT NOT NULL,
    first_event_id TEXT NOT NULL,
    PRIMARY KEY (company_id, document_id, revision),
    FOREIGN KEY (company_id, first_event_id) REFERENCES events (company_id, event_id),
    CHECK (
        (operation = 'upsert' AND supplier IS NOT NULL AND visibility IS NOT NULL AND excerpt IS NOT NULL)
        OR
        (operation = 'withdraw' AND supplier IS NULL AND visibility IS NULL AND excerpt IS NULL)
    )
);

CREATE TABLE documents (
    company_id TEXT NOT NULL REFERENCES companies (id),
    document_id TEXT NOT NULL,
    current_revision BIGINT NOT NULL CHECK (current_revision > 0),
    withdrawn BOOLEAN NOT NULL DEFAULT FALSE,
    supplier TEXT,
    supplier_norm TEXT,
    visibility TEXT CHECK (visibility IN ('operations', 'finance')),
    excerpt TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, document_id),
    CHECK (
        (withdrawn = FALSE AND supplier IS NOT NULL AND supplier_norm IS NOT NULL AND visibility IS NOT NULL AND excerpt IS NOT NULL)
        OR
        (withdrawn = TRUE AND supplier IS NULL AND supplier_norm IS NULL AND visibility IS NULL AND excerpt IS NULL)
    )
);

CREATE INDEX idx_documents_company_supplier_norm
    ON documents (company_id, supplier_norm);
