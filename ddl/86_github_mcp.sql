-- 86: GitHub OAuth Users, MCP API Token Extensions, Daily Quota & Audit Log
-- Idempotent: safe to re-run.

BEGIN;

CREATE TABLE IF NOT EXISTS bp_github_user (
    github_id            BIGINT PRIMARY KEY,
    login                TEXT NOT NULL,
    avatar_url           TEXT,
    html_url             TEXT,
    github_created_at    TIMESTAMPTZ NOT NULL,
    public_repos         INTEGER NOT NULL DEFAULT 0,
    recent_public_events INTEGER NOT NULL DEFAULT 0,
    is_eligible          BOOLEAN NOT NULL DEFAULT FALSE,
    eligibility_reason   TEXT,
    user_id              BIGINT REFERENCES bp_user(user_id) ON DELETE SET NULL,
    last_checked_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bp_github_user_login ON bp_github_user (login);

COMMENT ON TABLE bp_github_user IS 'GitHub OAuth 登录用户与 90 天账号年龄/公开活动资格审计';

ALTER TABLE bp_api_token
    ADD COLUMN IF NOT EXISTS github_id BIGINT REFERENCES bp_github_user(github_id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS daily_quota INTEGER NOT NULL DEFAULT 100;

CREATE INDEX IF NOT EXISTS idx_bp_api_token_github_id
    ON bp_api_token (github_id)
    WHERE github_id IS NOT NULL;

COMMENT ON COLUMN bp_api_token.github_id IS 'MCP 个人令牌关联的 GitHub 用户 ID（管理员签发令牌为 NULL）';
COMMENT ON COLUMN bp_api_token.daily_quota IS '单日调用配额（MCP 令牌默认 100 次/日）';

CREATE TABLE IF NOT EXISTS bp_mcp_quota_daily (
    subject_key  TEXT NOT NULL,
    usage_date   DATE NOT NULL,
    used_count   INTEGER NOT NULL DEFAULT 0,
    last_call_at TIMESTAMPTZ,
    PRIMARY KEY (subject_key, usage_date)
);

COMMENT ON TABLE bp_mcp_quota_daily IS 'MCP / API v1 每日调用配额计数（按 Asia/Shanghai 自然日）';

CREATE TABLE IF NOT EXISTS bp_mcp_call_log (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    github_id    BIGINT,
    token_id     UUID REFERENCES bp_api_token(token_id) ON DELETE SET NULL,
    tool_name    TEXT NOT NULL,
    args_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    status       INTEGER NOT NULL,
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    error_code   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bp_mcp_call_log_github_time
    ON bp_mcp_call_log (github_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bp_mcp_call_log_time
    ON bp_mcp_call_log (created_at DESC);

COMMENT ON TABLE bp_mcp_call_log IS 'MCP 工具调用审计日志';

COMMIT;
