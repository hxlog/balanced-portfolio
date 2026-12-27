-- 93: MCP OAuth 2.1 Authorization Server Tables
-- Idempotent: safe to re-run on bp_next / bp_next_* databases.

BEGIN;

CREATE TABLE IF NOT EXISTS bp_oauth_client (
    client_id                   TEXT PRIMARY KEY
                                CHECK (client_id ~ '^bp_mcp_client_[0-9a-f]{32}$'),
    client_name                 TEXT NOT NULL
                                CHECK (char_length(client_name) BETWEEN 1 AND 80),
    redirect_uris               TEXT[] NOT NULL
                                CHECK (cardinality(redirect_uris) BETWEEN 1 AND 8),
    grant_types                 TEXT[] NOT NULL
                                CHECK (cardinality(grant_types) BETWEEN 1 AND 2),
    scope                       TEXT NOT NULL DEFAULT 'market.read'
                                CHECK (scope = 'market.read'),
    token_endpoint_auth_method  TEXT NOT NULL DEFAULT 'none'
                                CHECK (token_endpoint_auth_method = 'none'),
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (grant_types <@ ARRAY['authorization_code', 'refresh_token']::text[]),
    CHECK ('authorization_code' = ANY(grant_types))
);

COMMENT ON TABLE bp_oauth_client IS 'MCP OAuth public loopback clients (no secrets)';

CREATE TABLE IF NOT EXISTS bp_oauth_pending_request (
    request_hash       TEXT PRIMARY KEY CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    client_id          TEXT NOT NULL REFERENCES bp_oauth_client(client_id) ON DELETE CASCADE,
    redirect_uri       TEXT NOT NULL CHECK (char_length(redirect_uri) BETWEEN 1 AND 512),
    scope              TEXT NOT NULL CHECK (scope = 'market.read'),
    state              TEXT NOT NULL CHECK (char_length(state) BETWEEN 1 AND 512),
    code_challenge     TEXT NOT NULL CHECK (code_challenge ~ '^[A-Za-z0-9_-]{43}$'),
    resource           TEXT NOT NULL CHECK (char_length(resource) BETWEEN 1 AND 512),
    browser_hash       TEXT NOT NULL CHECK (browser_hash ~ '^[0-9a-f]{64}$'),
    session_hash       TEXT CHECK (session_hash IS NULL OR session_hash ~ '^[0-9a-f]{64}$'),
    github_id          BIGINT REFERENCES bp_github_user(github_id) ON DELETE CASCADE,
    expires_at         TIMESTAMPTZ NOT NULL,
    consumed_at        TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((github_id IS NULL) = (session_hash IS NULL))
);

CREATE INDEX IF NOT EXISTS idx_bp_oauth_pending_expires
    ON bp_oauth_pending_request (expires_at);

COMMENT ON TABLE bp_oauth_pending_request IS 'Short-lived opaque pending authorization requests and one-use consent state';

CREATE TABLE IF NOT EXISTS bp_oauth_auth_code (
    code_hash          TEXT PRIMARY KEY CHECK (code_hash ~ '^[0-9a-f]{64}$'),
    client_id          TEXT NOT NULL REFERENCES bp_oauth_client(client_id) ON DELETE CASCADE,
    github_id          BIGINT NOT NULL REFERENCES bp_github_user(github_id) ON DELETE CASCADE,
    redirect_uri       TEXT NOT NULL CHECK (char_length(redirect_uri) BETWEEN 1 AND 512),
    scope              TEXT NOT NULL CHECK (scope = 'market.read'),
    resource           TEXT NOT NULL CHECK (char_length(resource) BETWEEN 1 AND 512),
    code_challenge     TEXT NOT NULL CHECK (code_challenge ~ '^[A-Za-z0-9_-]{43}$'),
    expires_at         TIMESTAMPTZ NOT NULL,
    consumed_at        TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bp_oauth_auth_code_expires
    ON bp_oauth_auth_code (expires_at);

COMMENT ON TABLE bp_oauth_auth_code IS 'One-use S256 PKCE authorization codes stored hashed at rest';

CREATE TABLE IF NOT EXISTS bp_oauth_refresh_token (
    refresh_id         UUID PRIMARY KEY,
    token_hash         TEXT NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    family_id          UUID NOT NULL,
    client_id          TEXT NOT NULL REFERENCES bp_oauth_client(client_id) ON DELETE CASCADE,
    github_id          BIGINT NOT NULL REFERENCES bp_github_user(github_id) ON DELETE CASCADE,
    resource           TEXT NOT NULL CHECK (char_length(resource) BETWEEN 1 AND 512),
    scope              TEXT NOT NULL CHECK (scope = 'market.read'),
    access_token_id    UUID NOT NULL REFERENCES bp_api_token(token_id) ON DELETE CASCADE,
    expires_at         TIMESTAMPTZ NOT NULL,
    rotated_at         TIMESTAMPTZ,
    revoked_at         TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bp_oauth_refresh_family
    ON bp_oauth_refresh_token (family_id);
CREATE INDEX IF NOT EXISTS idx_bp_oauth_refresh_access_token
    ON bp_oauth_refresh_token (access_token_id);
CREATE INDEX IF NOT EXISTS idx_bp_oauth_refresh_expires
    ON bp_oauth_refresh_token (expires_at);

COMMENT ON TABLE bp_oauth_refresh_token IS 'Rotating refresh credentials bound to client/resource/family and linked to bp_api_token';

COMMIT;
