-- 92: MCP 账户级滑动窗口配额、共享并发租约与可选收紧策略
-- 仅新增对象；不改写既有 bp_mcp_quota_daily，可重复执行。

BEGIN;

DO $guard$
BEGIN
    IF current_database() = 'postgres' THEN
        RAISE EXCEPTION '拒绝将 MCP 配额迁移应用到默认 postgres 数据库';
    END IF;
END
$guard$;

CREATE TABLE IF NOT EXISTS bp_mcp_account_policy (
    github_id            BIGINT PRIMARY KEY CHECK (github_id > 0),
    tool_per_second      INTEGER NOT NULL CHECK (tool_per_second BETWEEN 1 AND 2),
    tool_per_minute      INTEGER NOT NULL CHECK (tool_per_minute BETWEEN 1 AND 15),
    tool_per_day         INTEGER NOT NULL CHECK (tool_per_day BETWEEN 1 AND 100),
    concurrent           INTEGER NOT NULL CHECK (concurrent BETWEEN 1 AND 2),
    protocol_per_second  INTEGER NOT NULL CHECK (protocol_per_second BETWEEN 1 AND 5),
    protocol_per_minute  INTEGER NOT NULL CHECK (protocol_per_minute BETWEEN 1 AND 30)
);

COMMENT ON TABLE bp_mcp_account_policy IS 'MCP 账户级可选策略：仅允许把全局上限调低，不接受空值或隐式停用';
COMMENT ON COLUMN bp_mcp_account_policy.github_id IS 'GitHub 账户 ID，所有令牌共享该策略';
COMMENT ON COLUMN bp_mcp_account_policy.tool_per_second IS '工具调用每秒滑动窗口上限，仅可低于全局值 2';
COMMENT ON COLUMN bp_mcp_account_policy.tool_per_minute IS '工具调用每分钟滑动窗口上限，仅可低于全局值 15';
COMMENT ON COLUMN bp_mcp_account_policy.tool_per_day IS '工具调用上海自然日上限，仅可低于全局值 100';
COMMENT ON COLUMN bp_mcp_account_policy.concurrent IS '工具与协议共享并发租约上限，仅可低于全局值 2';
COMMENT ON COLUMN bp_mcp_account_policy.protocol_per_second IS '协议调用每秒滑动窗口上限，仅可低于全局值 5';
COMMENT ON COLUMN bp_mcp_account_policy.protocol_per_minute IS '协议调用每分钟滑动窗口上限，仅可低于全局值 30';

CREATE TABLE IF NOT EXISTS bp_mcp_request_ledger (
    lease_id          UUID PRIMARY KEY,
    subject_key       TEXT NOT NULL CHECK (subject_key ~ '^gh:[1-9][0-9]*$'),
    kind              TEXT NOT NULL CHECK (kind IN ('tool', 'protocol')),
    called_at         TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    lease_expires_at  TIMESTAMPTZ NOT NULL,
    released_at       TIMESTAMPTZ
);

COMMENT ON TABLE bp_mcp_request_ledger IS 'MCP 小型请求账本：仅保存账户主体、调用类别、DB 时间与并发租约，不保存原始参数';
COMMENT ON COLUMN bp_mcp_request_ledger.lease_id IS '单次已放行请求的唯一并发租约 ID，用于幂等释放';
COMMENT ON COLUMN bp_mcp_request_ledger.subject_key IS '账户共享主体键，固定为 gh:<github_id>，不同令牌不可拆分绕过';
COMMENT ON COLUMN bp_mcp_request_ledger.kind IS '请求类别：tool 或 protocol，用于独立滑动窗口';
COMMENT ON COLUMN bp_mcp_request_ledger.called_at IS '数据库 clock_timestamp 记录的放行时间，用于秒/分钟滑动窗口';
COMMENT ON COLUMN bp_mcp_request_ledger.lease_expires_at IS '并发租约绝对过期时间，固定为放行后 30 秒';
COMMENT ON COLUMN bp_mcp_request_ledger.released_at IS '主动释放时间；为空且未过期才计入活跃并发';

CREATE INDEX IF NOT EXISTS idx_bp_mcp_request_ledger_window
    ON bp_mcp_request_ledger (subject_key, kind, called_at DESC);
CREATE INDEX IF NOT EXISTS idx_bp_mcp_request_ledger_subject_time
    ON bp_mcp_request_ledger (subject_key, called_at);
CREATE INDEX IF NOT EXISTS idx_bp_mcp_request_ledger_active
    ON bp_mcp_request_ledger (subject_key, lease_expires_at)
    WHERE released_at IS NULL;

COMMENT ON INDEX idx_bp_mcp_request_ledger_window IS '按账户与类别快速统计秒/分钟滑动窗口和恢复时间';
COMMENT ON INDEX idx_bp_mcp_request_ledger_subject_time IS '按账户执行有界账本清理，删除十分钟以前的记录';
COMMENT ON INDEX idx_bp_mcp_request_ledger_active IS '按账户快速统计未释放租约并定位最早到期时间';

CREATE OR REPLACE FUNCTION bp_mcp_effective_limits(p_github_id BIGINT)
RETURNS TABLE (
    tool_per_second      INTEGER,
    tool_per_minute      INTEGER,
    tool_per_day         INTEGER,
    concurrent           INTEGER,
    protocol_per_second  INTEGER,
    protocol_per_minute  INTEGER
)
LANGUAGE sql
STABLE
AS $fn$
    SELECT
        CASE WHEN p.github_id IS NULL THEN 2 ELSE LEAST(2, p.tool_per_second) END,
        CASE WHEN p.github_id IS NULL THEN 15 ELSE LEAST(15, p.tool_per_minute) END,
        CASE WHEN p.github_id IS NULL THEN 100 ELSE LEAST(100, p.tool_per_day) END,
        CASE WHEN p.github_id IS NULL THEN 2 ELSE LEAST(2, p.concurrent) END,
        CASE WHEN p.github_id IS NULL THEN 5 ELSE LEAST(5, p.protocol_per_second) END,
        CASE WHEN p.github_id IS NULL THEN 30 ELSE LEAST(30, p.protocol_per_minute) END
    FROM (SELECT 1) AS one
    LEFT JOIN bp_mcp_account_policy AS p ON p.github_id = p_github_id;
$fn$;

COMMENT ON FUNCTION bp_mcp_effective_limits(BIGINT) IS '解析账户生效上限：无策略用全局值，有策略只能取更小值';

CREATE OR REPLACE FUNCTION bp_mcp_window_state(
    p_subject_key TEXT,
    p_kind TEXT,
    p_now TIMESTAMPTZ,
    p_window INTERVAL,
    p_limit INTEGER
)
RETURNS TABLE (
    used INTEGER,
    max_at TIMESTAMPTZ,
    recover_at TIMESTAMPTZ
)
LANGUAGE plpgsql
STABLE
AS $fn$
DECLARE
    v_used INTEGER;
    v_max_at TIMESTAMPTZ;
    v_oldest TIMESTAMPTZ;
BEGIN
    SELECT COUNT(*)::INTEGER, MAX(l.called_at)
      INTO v_used, v_max_at
      FROM bp_mcp_request_ledger AS l
     WHERE l.subject_key = p_subject_key
       AND l.kind = p_kind
       AND l.called_at > p_now - p_window;

    IF v_used >= p_limit THEN
        SELECT l.called_at
          INTO v_oldest
          FROM bp_mcp_request_ledger AS l
         WHERE l.subject_key = p_subject_key
           AND l.kind = p_kind
           AND l.called_at > p_now - p_window
         ORDER BY l.called_at ASC, l.lease_id ASC
         LIMIT 1 OFFSET (v_used - p_limit);
        used := v_used;
        max_at := v_max_at;
        recover_at := v_oldest + p_window;
    ELSE
        used := v_used;
        max_at := v_max_at;
        recover_at := p_now;
    END IF;
    RETURN NEXT;
END;
$fn$;

COMMENT ON FUNCTION bp_mcp_window_state(TEXT, TEXT, TIMESTAMP WITH TIME ZONE, INTERVAL, INTEGER) IS '计算单个滑动窗口的已用次数、完全清空时间及再次可用的精确恢复时间';

CREATE OR REPLACE FUNCTION bp_mcp_usage_snapshot(
    p_github_id BIGINT,
    p_subject_key TEXT,
    p_now TIMESTAMPTZ
)
RETURNS JSONB
LANGUAGE plpgsql
VOLATILE
AS $fn$
DECLARE
    v_fmt CONSTANT TEXT := 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"';
    v_lim RECORD;

    v_t_s_used INTEGER;
    v_t_s_max TIMESTAMPTZ;
    v_t_s_recover TIMESTAMPTZ;
    v_t_s_reset TIMESTAMPTZ;

    v_t_m_used INTEGER;
    v_t_m_max TIMESTAMPTZ;
    v_t_m_recover TIMESTAMPTZ;
    v_t_m_reset TIMESTAMPTZ;

    v_p_s_used INTEGER;
    v_p_s_max TIMESTAMPTZ;
    v_p_s_recover TIMESTAMPTZ;
    v_p_s_reset TIMESTAMPTZ;

    v_p_m_used INTEGER;
    v_p_m_max TIMESTAMPTZ;
    v_p_m_recover TIMESTAMPTZ;
    v_p_m_reset TIMESTAMPTZ;

    v_day_date DATE;
    v_day_reset TIMESTAMPTZ;
    v_day_used INTEGER;
    v_day_recover TIMESTAMPTZ;

    v_conc_active INTEGER;
    v_conc_earliest TIMESTAMPTZ;
    v_conc_recover TIMESTAMPTZ;

    v_tool_reason TEXT;
    v_tool_next TIMESTAMPTZ;
    v_tool_retry INTEGER;

    v_proto_reason TEXT;
    v_proto_next TIMESTAMPTZ;
    v_proto_retry INTEGER;
BEGIN
    SELECT * INTO v_lim FROM bp_mcp_effective_limits(p_github_id);

    SELECT w.used, w.max_at, w.recover_at
      INTO v_t_s_used, v_t_s_max, v_t_s_recover
      FROM bp_mcp_window_state(
          p_subject_key, 'tool', p_now, INTERVAL '1 second', v_lim.tool_per_second
      ) AS w;
    v_t_s_reset := CASE WHEN v_t_s_used > 0 THEN v_t_s_max + INTERVAL '1 second' ELSE p_now END;

    SELECT w.used, w.max_at, w.recover_at
      INTO v_t_m_used, v_t_m_max, v_t_m_recover
      FROM bp_mcp_window_state(
          p_subject_key, 'tool', p_now, INTERVAL '1 minute', v_lim.tool_per_minute
      ) AS w;
    v_t_m_reset := CASE WHEN v_t_m_used > 0 THEN v_t_m_max + INTERVAL '1 minute' ELSE p_now END;

    SELECT w.used, w.max_at, w.recover_at
      INTO v_p_s_used, v_p_s_max, v_p_s_recover
      FROM bp_mcp_window_state(
          p_subject_key, 'protocol', p_now, INTERVAL '1 second', v_lim.protocol_per_second
      ) AS w;
    v_p_s_reset := CASE WHEN v_p_s_used > 0 THEN v_p_s_max + INTERVAL '1 second' ELSE p_now END;

    SELECT w.used, w.max_at, w.recover_at
      INTO v_p_m_used, v_p_m_max, v_p_m_recover
      FROM bp_mcp_window_state(
          p_subject_key, 'protocol', p_now, INTERVAL '1 minute', v_lim.protocol_per_minute
      ) AS w;
    v_p_m_reset := CASE WHEN v_p_m_used > 0 THEN v_p_m_max + INTERVAL '1 minute' ELSE p_now END;

    v_day_date := (p_now AT TIME ZONE 'Asia/Shanghai')::DATE;
    v_day_reset := (
        (
            DATE_TRUNC('day', p_now AT TIME ZONE 'Asia/Shanghai')
            + INTERVAL '1 day'
        ) AT TIME ZONE 'Asia/Shanghai'
    );

    SELECT q.used_count
      INTO v_day_used
      FROM bp_mcp_quota_daily AS q
     WHERE q.subject_key = p_subject_key
       AND q.usage_date = v_day_date
     LIMIT 1;
    v_day_used := COALESCE(v_day_used, 0);
    v_day_recover := CASE
        WHEN v_day_used >= v_lim.tool_per_day THEN v_day_reset
        ELSE p_now
    END;

    SELECT COUNT(*)::INTEGER, MIN(l.lease_expires_at)
      INTO v_conc_active, v_conc_earliest
      FROM bp_mcp_request_ledger AS l
     WHERE l.subject_key = p_subject_key
       AND l.released_at IS NULL
       AND l.lease_expires_at > p_now;

    IF v_conc_active >= v_lim.concurrent THEN
        SELECT l.lease_expires_at
          INTO v_conc_recover
          FROM bp_mcp_request_ledger AS l
         WHERE l.subject_key = p_subject_key
           AND l.released_at IS NULL
           AND l.lease_expires_at > p_now
         ORDER BY l.lease_expires_at ASC, l.lease_id ASC
         LIMIT 1 OFFSET (v_conc_active - v_lim.concurrent);
    ELSE
        v_conc_recover := p_now;
    END IF;

    IF v_t_s_used >= v_lim.tool_per_second THEN
        v_tool_reason := 'second';
    ELSIF v_t_m_used >= v_lim.tool_per_minute THEN
        v_tool_reason := 'minute';
    ELSIF v_day_used >= v_lim.tool_per_day THEN
        v_tool_reason := 'day';
    ELSIF v_conc_active >= v_lim.concurrent THEN
        v_tool_reason := 'concurrent';
    ELSE
        v_tool_reason := NULL;
    END IF;

    v_tool_next := GREATEST(
        v_t_s_recover,
        v_t_m_recover,
        v_day_recover,
        v_conc_recover
    );
    IF v_tool_reason IS NULL THEN
        v_tool_retry := 0;
    ELSE
        v_tool_retry := GREATEST(
            1,
            CEIL(EXTRACT(EPOCH FROM (v_tool_next - p_now)))::INTEGER
        );
    END IF;

    IF v_p_s_used >= v_lim.protocol_per_second THEN
        v_proto_reason := 'second';
    ELSIF v_p_m_used >= v_lim.protocol_per_minute THEN
        v_proto_reason := 'minute';
    ELSIF v_conc_active >= v_lim.concurrent THEN
        v_proto_reason := 'concurrent';
    ELSE
        v_proto_reason := NULL;
    END IF;

    v_proto_next := GREATEST(
        v_p_s_recover,
        v_p_m_recover,
        v_conc_recover
    );
    IF v_proto_reason IS NULL THEN
        v_proto_retry := 0;
    ELSE
        v_proto_retry := GREATEST(
            1,
            CEIL(EXTRACT(EPOCH FROM (v_proto_next - p_now)))::INTEGER
        );
    END IF;

    RETURN jsonb_build_object(
        'githubId', p_github_id,
        'subjectKey', p_subject_key,
        'serverTime', TO_CHAR(p_now AT TIME ZONE 'UTC', v_fmt),
        'serverEpoch', FLOOR(EXTRACT(EPOCH FROM p_now))::BIGINT,
        'serverEpochMs', FLOOR(EXTRACT(EPOCH FROM p_now) * 1000)::BIGINT,
        'limits', jsonb_build_object(
            'tool', jsonb_build_object(
                'perSecond', v_lim.tool_per_second,
                'perMinute', v_lim.tool_per_minute,
                'perDay', v_lim.tool_per_day
            ),
            'protocol', jsonb_build_object(
                'perSecond', v_lim.protocol_per_second,
                'perMinute', v_lim.protocol_per_minute
            ),
            'concurrent', v_lim.concurrent
        ),
        'tool', jsonb_build_object(
            'second', jsonb_build_object(
                'used', v_t_s_used,
                'limit', v_lim.tool_per_second,
                'remaining', GREATEST(0, v_lim.tool_per_second - v_t_s_used),
                'resetAt', TO_CHAR(v_t_s_reset AT TIME ZONE 'UTC', v_fmt),
                'resetEpoch', CEIL(EXTRACT(EPOCH FROM v_t_s_reset))::BIGINT,
                'recoverAt', TO_CHAR(v_t_s_recover AT TIME ZONE 'UTC', v_fmt),
                'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_t_s_recover))::BIGINT
            ),
            'minute', jsonb_build_object(
                'used', v_t_m_used,
                'limit', v_lim.tool_per_minute,
                'remaining', GREATEST(0, v_lim.tool_per_minute - v_t_m_used),
                'resetAt', TO_CHAR(v_t_m_reset AT TIME ZONE 'UTC', v_fmt),
                'resetEpoch', CEIL(EXTRACT(EPOCH FROM v_t_m_reset))::BIGINT,
                'recoverAt', TO_CHAR(v_t_m_recover AT TIME ZONE 'UTC', v_fmt),
                'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_t_m_recover))::BIGINT
            ),
            'day', jsonb_build_object(
                'date', TO_CHAR(v_day_date, 'YYYY-MM-DD'),
                'used', v_day_used,
                'limit', v_lim.tool_per_day,
                'remaining', GREATEST(0, v_lim.tool_per_day - v_day_used),
                'resetAt', TO_CHAR(v_day_reset AT TIME ZONE 'UTC', v_fmt),
                'resetEpoch', CEIL(EXTRACT(EPOCH FROM v_day_reset))::BIGINT,
                'recoverAt', TO_CHAR(v_day_recover AT TIME ZONE 'UTC', v_fmt),
                'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_day_recover))::BIGINT
            ),
            'canCall', v_tool_reason IS NULL,
            'reason', v_tool_reason,
            'retryAfter', v_tool_retry,
            'nextEligibleAt', TO_CHAR(v_tool_next AT TIME ZONE 'UTC', v_fmt),
            'nextEligibleEpoch', CEIL(EXTRACT(EPOCH FROM v_tool_next))::BIGINT
        ),
        'protocol', jsonb_build_object(
            'second', jsonb_build_object(
                'used', v_p_s_used,
                'limit', v_lim.protocol_per_second,
                'remaining', GREATEST(0, v_lim.protocol_per_second - v_p_s_used),
                'resetAt', TO_CHAR(v_p_s_reset AT TIME ZONE 'UTC', v_fmt),
                'resetEpoch', CEIL(EXTRACT(EPOCH FROM v_p_s_reset))::BIGINT,
                'recoverAt', TO_CHAR(v_p_s_recover AT TIME ZONE 'UTC', v_fmt),
                'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_p_s_recover))::BIGINT
            ),
            'minute', jsonb_build_object(
                'used', v_p_m_used,
                'limit', v_lim.protocol_per_minute,
                'remaining', GREATEST(0, v_lim.protocol_per_minute - v_p_m_used),
                'resetAt', TO_CHAR(v_p_m_reset AT TIME ZONE 'UTC', v_fmt),
                'resetEpoch', CEIL(EXTRACT(EPOCH FROM v_p_m_reset))::BIGINT,
                'recoverAt', TO_CHAR(v_p_m_recover AT TIME ZONE 'UTC', v_fmt),
                'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_p_m_recover))::BIGINT
            ),
            'canCall', v_proto_reason IS NULL,
            'reason', v_proto_reason,
            'retryAfter', v_proto_retry,
            'nextEligibleAt', TO_CHAR(v_proto_next AT TIME ZONE 'UTC', v_fmt),
            'nextEligibleEpoch', CEIL(EXTRACT(EPOCH FROM v_proto_next))::BIGINT
        ),
        'concurrency', jsonb_build_object(
            'active', v_conc_active,
            'limit', v_lim.concurrent,
            'remaining', GREATEST(0, v_lim.concurrent - v_conc_active),
            'earliestExpiresAt', CASE
                WHEN v_conc_earliest IS NULL THEN NULL::TEXT
                ELSE TO_CHAR(v_conc_earliest AT TIME ZONE 'UTC', v_fmt)
            END,
            'earliestExpireEpoch', CASE
                WHEN v_conc_earliest IS NULL THEN NULL::BIGINT
                ELSE CEIL(EXTRACT(EPOCH FROM v_conc_earliest))::BIGINT
            END,
            'recoverAt', TO_CHAR(v_conc_recover AT TIME ZONE 'UTC', v_fmt),
            'recoverEpoch', CEIL(EXTRACT(EPOCH FROM v_conc_recover))::BIGINT
        ),
        'canCall', v_tool_reason IS NULL,
        'reason', v_tool_reason,
        'retryAfter', v_tool_retry,
        'nextEligibleAt', TO_CHAR(v_tool_next AT TIME ZONE 'UTC', v_fmt),
        'nextEligibleEpoch', CEIL(EXTRACT(EPOCH FROM v_tool_next))::BIGINT
    );
END;
$fn$;

COMMENT ON FUNCTION bp_mcp_usage_snapshot(BIGINT, TEXT, TIMESTAMP WITH TIME ZONE) IS '以指定数据库时刻生成账户完整配额快照，供读取、预留与门户复用同一算法';

CREATE OR REPLACE FUNCTION bp_mcp_reserve(p_github_id BIGINT, p_kind TEXT)
RETURNS JSONB
LANGUAGE plpgsql
VOLATILE
AS $fn$
DECLARE
    v_subject TEXT;
    v_now TIMESTAMPTZ;
    v_usage JSONB;
    v_allowed BOOLEAN;
    v_reason TEXT;
    v_retry INTEGER;
    v_day_limit INTEGER;
    v_lease UUID;
BEGIN
    IF p_github_id IS NULL OR p_github_id <= 0 THEN
        RAISE EXCEPTION 'invalid github_id for MCP quota';
    END IF;
    IF p_kind IS NULL OR p_kind NOT IN ('tool', 'protocol') THEN
        RAISE EXCEPTION 'invalid MCP request kind';
    END IF;

    v_subject := 'gh:' || p_github_id::TEXT;
    PERFORM pg_advisory_xact_lock(hashtextextended(v_subject, 0));
    SELECT clock_timestamp() INTO v_now;

    DELETE FROM bp_mcp_request_ledger
     WHERE subject_key = v_subject
       AND called_at < v_now - INTERVAL '10 minutes';

    v_usage := bp_mcp_usage_snapshot(p_github_id, v_subject, v_now);

    IF p_kind = 'tool' THEN
        v_allowed := (v_usage #>> '{tool,canCall}')::BOOLEAN;
        v_reason := v_usage #>> '{tool,reason}';
        v_retry := COALESCE((v_usage #>> '{tool,retryAfter}')::INTEGER, 0);
        v_day_limit := (v_usage #>> '{tool,day,limit}')::INTEGER;
    ELSE
        v_allowed := (v_usage #>> '{protocol,canCall}')::BOOLEAN;
        v_reason := v_usage #>> '{protocol,reason}';
        v_retry := COALESCE((v_usage #>> '{protocol,retryAfter}')::INTEGER, 0);
    END IF;

    IF v_allowed IS NULL THEN
        RAISE EXCEPTION 'MCP quota snapshot did not return eligibility';
    END IF;

    IF v_allowed THEN
        v_lease := GEN_RANDOM_UUID();
        INSERT INTO bp_mcp_request_ledger (
            lease_id, subject_key, kind, called_at, lease_expires_at, released_at
        )
        VALUES (
            v_lease, v_subject, p_kind, v_now, v_now + INTERVAL '30 seconds', NULL
        );

        IF p_kind = 'tool' THEN
            IF v_day_limit IS NULL THEN
                RAISE EXCEPTION 'MCP daily limit missing from snapshot';
            END IF;
            INSERT INTO bp_mcp_quota_daily AS q (
                subject_key, usage_date, used_count, last_call_at
            )
            VALUES (
                v_subject, (v_now AT TIME ZONE 'Asia/Shanghai')::DATE, 1, v_now
            )
            ON CONFLICT (subject_key, usage_date) DO UPDATE
                SET used_count = q.used_count + 1,
                    last_call_at = v_now
                WHERE q.used_count < v_day_limit;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'MCP daily quota changed concurrently';
            END IF;
        END IF;

        v_usage := bp_mcp_usage_snapshot(p_github_id, v_subject, v_now);
        RETURN jsonb_build_object(
            'allowed', TRUE,
            'leaseId', v_lease,
            'usage', v_usage,
            'reason', NULL::TEXT,
            'retryAfter', 0
        );
    END IF;

    IF v_reason IS NULL THEN
        RAISE EXCEPTION 'MCP denied reservation without reason';
    END IF;

    RETURN jsonb_build_object(
        'allowed', FALSE,
        'leaseId', NULL::TEXT,
        'usage', v_usage,
        'reason', v_reason,
        'retryAfter', GREATEST(1, COALESCE(v_retry, 1))
    );
END;
$fn$;

COMMENT ON FUNCTION bp_mcp_reserve(BIGINT, TEXT) IS '账户主体事务内加咨询锁后以数据库时钟检查并原子占用配额、日计数和 30 秒并发租约；拒绝时不扣减';

CREATE OR REPLACE FUNCTION bp_mcp_read_usage(p_github_id BIGINT)
RETURNS JSONB
LANGUAGE plpgsql
VOLATILE
AS $fn$
DECLARE
    v_subject TEXT;
    v_now TIMESTAMPTZ;
BEGIN
    IF p_github_id IS NULL OR p_github_id <= 0 THEN
        RAISE EXCEPTION 'invalid github_id for MCP quota';
    END IF;

    v_subject := 'gh:' || p_github_id::TEXT;
    PERFORM pg_advisory_xact_lock(hashtextextended(v_subject, 0));
    SELECT clock_timestamp() INTO v_now;
    RETURN bp_mcp_usage_snapshot(p_github_id, v_subject, v_now);
END;
$fn$;

COMMENT ON FUNCTION bp_mcp_read_usage(BIGINT) IS '与预留使用同一咨询锁、数据库时钟和快照算法读取账户当前配额状态';

CREATE OR REPLACE FUNCTION bp_mcp_release_lease(p_lease_id UUID)
RETURNS VOID
LANGUAGE sql
VOLATILE
AS $fn$
    UPDATE bp_mcp_request_ledger
       SET released_at = clock_timestamp()
     WHERE lease_id = p_lease_id
       AND released_at IS NULL;
$fn$;

COMMENT ON FUNCTION bp_mcp_release_lease(UUID) IS '按租约 ID 独立且幂等地释放并发占用，不依赖工具成功且不改动滑动窗口账本';

COMMIT;
