-- 97: 基金目录/净值同步补充（主表补充列、日净值、原始 ODS 快照、来源冲突）。
-- 目标环境：PostgreSQL 18+；仅允许 bp_next 或 bp_next_* 数据库。
-- 幂等增量；不删除、不清空、不改写既有原始数据。

BEGIN;

SET LOCAL search_path = public, pg_catalog;

DO $$
BEGIN
    IF NOT (current_database() = 'bp_next' OR left(current_database(), 8) = 'bp_next_') THEN
        RAISE EXCEPTION '97_fund_catalog.sql 仅允许在 bp_next 或 bp_next_* 执行，当前库：%',
            current_database();
    END IF;
END $$;

-- 1. 基金主数据
CREATE TABLE IF NOT EXISTS public.bp_fund_master (
    fund_code text NOT NULL,
    name text,
    company_name text,
    risk_grade text,
    is_etf boolean NOT NULL DEFAULT FALSE,
    updated_at timestamptz NOT NULL DEFAULT now(),
    manager text,
    fund_type text,
    management_fee numeric,
    custody_fee numeric,
    established_date date,
    fund_scale numeric,
    benchmark text,
    is_lof boolean NOT NULL DEFAULT FALSE,
    is_feeder boolean NOT NULL DEFAULT FALSE,
    fund_scale_as_of date,
    catalog_captured_at timestamptz,
    profile_captured_at timestamptz,
    CONSTRAINT bp_fund_master_pkey PRIMARY KEY (fund_code)
);

ALTER TABLE public.bp_fund_master
    ADD COLUMN IF NOT EXISTS name text,
    ADD COLUMN IF NOT EXISTS company_name text,
    ADD COLUMN IF NOT EXISTS risk_grade text,
    ADD COLUMN IF NOT EXISTS is_etf boolean,
    ADD COLUMN IF NOT EXISTS updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS manager text,
    ADD COLUMN IF NOT EXISTS fund_type text,
    ADD COLUMN IF NOT EXISTS management_fee numeric,
    ADD COLUMN IF NOT EXISTS custody_fee numeric,
    ADD COLUMN IF NOT EXISTS established_date date,
    ADD COLUMN IF NOT EXISTS fund_scale numeric,
    ADD COLUMN IF NOT EXISTS benchmark text,
    ADD COLUMN IF NOT EXISTS is_lof boolean,
    ADD COLUMN IF NOT EXISTS is_feeder boolean,
    ADD COLUMN IF NOT EXISTS fund_scale_as_of date,
    ADD COLUMN IF NOT EXISTS catalog_captured_at timestamptz,
    ADD COLUMN IF NOT EXISTS profile_captured_at timestamptz;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_master'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.bp_fund_master
            ADD CONSTRAINT bp_fund_master_pkey PRIMARY KEY (fund_code);
    END IF;
END $$;

COMMENT ON TABLE public.bp_fund_master IS
    '基金主数据表（单位：元/份/费率等按列注释；仅新增或更新，不删除既有记录）';
COMMENT ON COLUMN public.bp_fund_master.fund_code IS
    '基金代码（单位：无，六位数字文本；主键）';
COMMENT ON COLUMN public.bp_fund_master.name IS
    '基金简称/名称（单位：无，文本；来自基金目录）';
COMMENT ON COLUMN public.bp_fund_master.company_name IS
    '基金管理公司名称（单位：无，文本；缺失保留 NULL，不推断）';
COMMENT ON COLUMN public.bp_fund_master.risk_grade IS
    '基金风险等级（单位：无，文本；缺失保留 NULL，不推断）';
COMMENT ON COLUMN public.bp_fund_master.is_etf IS
    '是否 ETF（单位：无，布尔值；仅名称/类型含 ETF 且非 LOF/联接时为 TRUE；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.updated_at IS
    '主数据最近更新时间（单位：含时区的时间戳；目录/档案变化时更新）';
COMMENT ON COLUMN public.bp_fund_master.manager IS
    '现任基金经理（单位：无，文本；多个以逗号分隔；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.fund_type IS
    '基金类型/分类（单位：无，文本；来自基金目录）';
COMMENT ON COLUMN public.bp_fund_master.management_fee IS
    '管理费年费率（单位：百分比数值，%/年；如 1.5 表示 1.5%/年；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.custody_fee IS
    '托管费年费率（单位：百分比数值，%/年；如 0.25 表示 0.25%/年；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.established_date IS
    '基金成立日期（单位：日，日期粒度；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.fund_scale IS
    '基金规模（单位：元，人民币元；由亿元乘以 100000000 换算；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.benchmark IS
    '基金业绩比较基准原始说明（单位：无，文本；缺失 NULL，不推断）';
COMMENT ON COLUMN public.bp_fund_master.is_lof IS
    '是否 LOF（单位：无，布尔值；名称/类型含 LOF 时为 TRUE；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.is_feeder IS
    '是否 ETF 联接/连接基金（单位：无，布尔值；名称/类型含 联接/连接 时为 TRUE；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.fund_scale_as_of IS
    '基金规模对应日期（单位：日，日期粒度；规模序列最新分类日期；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.catalog_captured_at IS
    '基金目录最近观测时间（单位：含时区的时间戳；来源缓存 captured_at）';
COMMENT ON COLUMN public.bp_fund_master.profile_captured_at IS
    '基金档案最近观测时间（单位：含时区的时间戳；来源缓存 captured_at）';

-- 2. 基金日净值
CREATE TABLE IF NOT EXISTS public.bp_fund_nav_daily (
    fund_code text NOT NULL,
    trade_date date NOT NULL,
    nav numeric NOT NULL,
    acc_nav numeric,
    source text NOT NULL,
    captured_at timestamptz NOT NULL,
    CONSTRAINT bp_fund_nav_daily_pkey PRIMARY KEY (fund_code, trade_date),
    CONSTRAINT bp_fund_nav_daily_fund_code_fkey
        FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

ALTER TABLE public.bp_fund_nav_daily
    ADD COLUMN IF NOT EXISTS nav numeric,
    ADD COLUMN IF NOT EXISTS acc_nav numeric,
    ADD COLUMN IF NOT EXISTS source text,
    ADD COLUMN IF NOT EXISTS captured_at timestamptz;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_nav_daily'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.bp_fund_nav_daily
            ADD CONSTRAINT bp_fund_nav_daily_pkey
            PRIMARY KEY (fund_code, trade_date);
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_nav_daily'::regclass
          AND conname = 'bp_fund_nav_daily_fund_code_fkey'
    ) THEN
        ALTER TABLE public.bp_fund_nav_daily
            ADD CONSTRAINT bp_fund_nav_daily_fund_code_fkey
            FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
            ON UPDATE RESTRICT ON DELETE RESTRICT
            NOT VALID;
    END IF;
END $$;

COMMENT ON TABLE public.bp_fund_nav_daily IS
    '基金日净值表（单位：净值元/份；主键 fund_code+trade_date；来源观测时间见 captured_at）';
COMMENT ON COLUMN public.bp_fund_nav_daily.fund_code IS
    '基金代码（单位：无，六位数字文本；外键指向 bp_fund_master.fund_code）';
COMMENT ON COLUMN public.bp_fund_nav_daily.trade_date IS
    '净值业务日期（单位：日，日期粒度；上海时区；与 fund_code 组成主键）';
COMMENT ON COLUMN public.bp_fund_nav_daily.nav IS
    '单位净值（单位：元/份，numeric；正数；上游缺失时不写入）';
COMMENT ON COLUMN public.bp_fund_nav_daily.acc_nav IS
    '累计净值（单位：元/份，numeric；缺失 NULL，不推断）';
COMMENT ON COLUMN public.bp_fund_nav_daily.source IS
    '净值来源标识（单位：无，文本；如 em_pingzhongdata）';
COMMENT ON COLUMN public.bp_fund_nav_daily.captured_at IS
    '上游响应观测时间（单位：含时区的时间戳；与本地缓存 captured_at 一致）';

-- 3. 原始 ODS 快照元数据（gzip 原文通过 cache_relpath 指向）
CREATE TABLE IF NOT EXISTS public.bp_fund_source_snapshot (
    snapshot_id bigint GENERATED ALWAYS AS IDENTITY,
    source text NOT NULL,
    fund_code text,
    captured_at timestamptz NOT NULL,
    body_sha256 text NOT NULL,
    body_size bigint NOT NULL,
    cache_relpath text NOT NULL,
    url text NOT NULL,
    is_money_market boolean NOT NULL,
    CONSTRAINT bp_fund_source_snapshot_pkey PRIMARY KEY (snapshot_id),
    CONSTRAINT bp_fund_source_snapshot_sha_chk
        CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT bp_fund_source_snapshot_size_chk
        CHECK (body_size >= 0),
    CONSTRAINT bp_fund_source_snapshot_url_chk
        CHECK (url ~ '^https://[^[:space:]]+$'),
    CONSTRAINT bp_fund_source_snapshot_fund_code_fkey
        FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

ALTER TABLE public.bp_fund_source_snapshot
    ADD COLUMN IF NOT EXISTS snapshot_id bigint GENERATED ALWAYS AS IDENTITY,
    ADD COLUMN IF NOT EXISTS source text,
    ADD COLUMN IF NOT EXISTS fund_code text,
    ADD COLUMN IF NOT EXISTS captured_at timestamptz,
    ADD COLUMN IF NOT EXISTS body_sha256 text,
    ADD COLUMN IF NOT EXISTS body_size bigint,
    ADD COLUMN IF NOT EXISTS cache_relpath text,
    ADD COLUMN IF NOT EXISTS url text,
    ADD COLUMN IF NOT EXISTS is_money_market boolean;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_source_snapshot'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.bp_fund_source_snapshot
            ADD CONSTRAINT bp_fund_source_snapshot_pkey PRIMARY KEY (snapshot_id);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS bp_fund_source_snapshot_natural_uq
    ON public.bp_fund_source_snapshot (source, fund_code, captured_at, body_sha256)
    NULLS NOT DISTINCT;

CREATE INDEX IF NOT EXISTS bp_fund_source_snapshot_fund_idx
    ON public.bp_fund_source_snapshot (fund_code, captured_at DESC);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_source_snapshot'::regclass
          AND conname = 'bp_fund_source_snapshot_fund_code_fkey'
    ) THEN
        ALTER TABLE public.bp_fund_source_snapshot
            ADD CONSTRAINT bp_fund_source_snapshot_fund_code_fkey
            FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
            ON UPDATE RESTRICT ON DELETE RESTRICT
            NOT VALID;
    END IF;
END $$;

COMMENT ON TABLE public.bp_fund_source_snapshot IS
    '基金目录/pingzhongdata 原始响应 ODS 快照元数据（单位：字节与文本；gzip 原文按 cache_relpath 保存）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.snapshot_id IS
    '快照代理主键（单位：无，bigint 标识）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.source IS
    '来源标识（单位：无，文本；em_fund_catalog 或 em_pingzhongdata）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.fund_code IS
    '基金代码（单位：无，六位数字文本；目录快照为 NULL；外键指向 bp_fund_master.fund_code）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.captured_at IS
    '响应观测时间（单位：含时区的时间戳；与缓存文件名时间戳同源）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.body_sha256 IS
    '原始响应体 SHA-256（单位：无，64 位十六进制文本）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.body_size IS
    '原始响应体字节数（单位：字节，bigint）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.cache_relpath IS
    '缓存相对路径（单位：无，POSIX 相对路径文本）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.url IS
    '上游 HTTPS URL（单位：无，文本）';
COMMENT ON COLUMN public.bp_fund_source_snapshot.is_money_market IS
    '是否货币基金（单位：无，布尔值；目录快照为 FALSE）';

-- 4. 日净值来源冲突（仅记录，不覆盖既有来源）
CREATE TABLE IF NOT EXISTS public.bp_fund_nav_conflict (
    fund_code text NOT NULL,
    trade_date date NOT NULL,
    existing_source text NOT NULL,
    incoming_source text NOT NULL,
    existing_nav numeric,
    existing_acc_nav numeric,
    incoming_nav numeric,
    incoming_acc_nav numeric,
    incoming_captured_at timestamptz,
    detected_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT bp_fund_nav_conflict_pkey
        PRIMARY KEY (fund_code, trade_date, existing_source, incoming_source),
    CONSTRAINT bp_fund_nav_conflict_fund_code_fkey
        FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT bp_fund_nav_conflict_nav_fkey
        FOREIGN KEY (fund_code, trade_date)
        REFERENCES public.bp_fund_nav_daily(fund_code, trade_date)
        ON UPDATE RESTRICT ON DELETE RESTRICT
);

ALTER TABLE public.bp_fund_nav_conflict
    ADD COLUMN IF NOT EXISTS existing_nav numeric,
    ADD COLUMN IF NOT EXISTS existing_acc_nav numeric,
    ADD COLUMN IF NOT EXISTS incoming_nav numeric,
    ADD COLUMN IF NOT EXISTS incoming_acc_nav numeric,
    ADD COLUMN IF NOT EXISTS incoming_captured_at timestamptz,
    ADD COLUMN IF NOT EXISTS detected_at timestamptz DEFAULT now();

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_nav_conflict'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.bp_fund_nav_conflict
            ADD CONSTRAINT bp_fund_nav_conflict_pkey
            PRIMARY KEY (fund_code, trade_date, existing_source, incoming_source);
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_nav_conflict'::regclass
          AND conname = 'bp_fund_nav_conflict_fund_code_fkey'
    ) THEN
        ALTER TABLE public.bp_fund_nav_conflict
            ADD CONSTRAINT bp_fund_nav_conflict_fund_code_fkey
            FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)
            ON UPDATE RESTRICT ON DELETE RESTRICT
            NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.bp_fund_nav_conflict'::regclass
          AND conname = 'bp_fund_nav_conflict_nav_fkey'
    ) THEN
        ALTER TABLE public.bp_fund_nav_conflict
            ADD CONSTRAINT bp_fund_nav_conflict_nav_fkey
            FOREIGN KEY (fund_code, trade_date)
            REFERENCES public.bp_fund_nav_daily(fund_code, trade_date)
            ON UPDATE RESTRICT ON DELETE RESTRICT
            NOT VALID;
    END IF;
END $$;

COMMENT ON TABLE public.bp_fund_nav_conflict IS
    '基金日净值来源冲突表（单位：净值元/份；保留既有来源净值，不覆盖、不删除）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.fund_code IS
    '基金代码（单位：无，六位数字文本；外键指向 bp_fund_master.fund_code）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.trade_date IS
    '净值业务日期（单位：日，日期粒度；与 fund_code 等组成主键）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.existing_source IS
    '既有净值来源标识（单位：无，文本）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.incoming_source IS
    '新流入净值来源标识（单位：无，文本）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.existing_nav IS
    '既有单位净值（单位：元/份，numeric；可空）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.existing_acc_nav IS
    '既有累计净值（单位：元/份，numeric；可空）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.incoming_nav IS
    '新流入单位净值（单位：元/份，numeric；可空）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.incoming_acc_nav IS
    '新流入累计净值（单位：元/份，numeric；可空）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.incoming_captured_at IS
    '新流入观测时间（单位：含时区的时间戳；可空）';
COMMENT ON COLUMN public.bp_fund_nav_conflict.detected_at IS
    '冲突检测时间（单位：含时区的时间戳；默认 now()）';

CREATE INDEX IF NOT EXISTS bp_fund_master_etf_idx
    ON public.bp_fund_master (is_etf, fund_code);

COMMIT;
