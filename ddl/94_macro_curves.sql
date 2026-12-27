-- 宏观曲线版本化观测、目录、检查点与派生利差视图（PostgreSQL 18）
-- 说明：不修改 public.bp_macro_series（保留 cn_10y_yield 等旧数据）；新观测全部写入
-- public.bp_macro_observation，相邻同值版本由触发器抑制，as_of 函数仅读取给定时间
-- 已知的版本；所有中文备注均说明时间字段、单位与不伪造发布时间的约定。

CREATE SCHEMA IF NOT EXISTS ads;

CREATE TABLE IF NOT EXISTS public.bp_macro_observation (
    series_code text NOT NULL,
    trade_date date NOT NULL,
    value numeric NOT NULL,
    unit text NOT NULL,
    source text NOT NULL,
    published_at timestamptz,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT bp_macro_observation_pk
        PRIMARY KEY (series_code, trade_date, source, observed_at)
);

CREATE INDEX IF NOT EXISTS bp_macro_observation_series_date_idx
    ON public.bp_macro_observation (series_code, trade_date, observed_at DESC);
CREATE INDEX IF NOT EXISTS bp_macro_observation_observed_idx
    ON public.bp_macro_observation (observed_at);

COMMENT ON TABLE public.bp_macro_observation IS
    '宏观曲线版本化观测：按系列、交易日、来源、采集时间保存；不覆盖旧版本，不修改 bp_macro_series。';
COMMENT ON COLUMN public.bp_macro_observation.series_code IS
    '序列代码，例如 cn_10y_yield、us_10y_yield、sofr；与旧表沿用同名代码但物理隔离。';
COMMENT ON COLUMN public.bp_macro_observation.trade_date IS
    '数据所属交易日或统计日期（日期，不含时区）。';
COMMENT ON COLUMN public.bp_macro_observation.value IS
    '观测值；收益率/利差按 unit 约定保存，缺失不补，允许负值。';
COMMENT ON COLUMN public.bp_macro_observation.unit IS
    '单位：百分数用 %，基点用 bp，百分点用 pp，金额用 USD millions 或 USD billions，比例用 ratio。';
COMMENT ON COLUMN public.bp_macro_observation.source IS
    '来源标识：treasury、real、cn、cn2、gz、sofr、liquidity 或 derived。';
COMMENT ON COLUMN public.bp_macro_observation.published_at IS
    '数据源明确给出的发布时间；未知时必须为 NULL，禁止用采集时间冒充发布时间。';
COMMENT ON COLUMN public.bp_macro_observation.observed_at IS
    '本版本进入数据库的采集时间，默认 clock_timestamp()；不是发布时间，用于版本排序与 as_of 查询。';

CREATE OR REPLACE FUNCTION public.bp_macro_observation_suppress_adjacent_duplicate()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    previous_value numeric;
    previous_unit text;
    previous_published_at timestamptz;
BEGIN
    SELECT o.value, o.unit, o.published_at
      INTO previous_value, previous_unit, previous_published_at
      FROM public.bp_macro_observation AS o
     WHERE o.series_code = NEW.series_code
       AND o.trade_date = NEW.trade_date
       AND o.source = NEW.source
       AND o.observed_at < NEW.observed_at
     ORDER BY o.observed_at DESC
     LIMIT 1;

    IF FOUND
       AND previous_value IS NOT DISTINCT FROM NEW.value
       AND previous_unit IS NOT DISTINCT FROM NEW.unit
       AND previous_published_at IS NOT DISTINCT FROM NEW.published_at THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;

COMMENT ON FUNCTION public.bp_macro_observation_suppress_adjacent_duplicate() IS
    '插入前比较同一序列、交易日、来源的上一版本；值与单位、发布时间均未变化时抑制重复版本。';

DROP TRIGGER IF EXISTS bp_macro_observation_suppress_adjacent_duplicate_trg
    ON public.bp_macro_observation;
CREATE TRIGGER bp_macro_observation_suppress_adjacent_duplicate_trg
    BEFORE INSERT ON public.bp_macro_observation
    FOR EACH ROW
    EXECUTE FUNCTION public.bp_macro_observation_suppress_adjacent_duplicate();

COMMENT ON TRIGGER bp_macro_observation_suppress_adjacent_duplicate_trg
    ON public.bp_macro_observation IS
    '相邻同值版本抑制触发器，避免每日重复抓取产生无意义版本。';

CREATE TABLE IF NOT EXISTS public.bp_macro_catalog (
    series_code text PRIMARY KEY,
    display_name text NOT NULL,
    source text NOT NULL,
    source_url text,
    provenance text NOT NULL,
    frequency text NOT NULL,
    unit text NOT NULL,
    timezone text NOT NULL,
    conventions text NOT NULL,
    is_derived boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

COMMENT ON TABLE public.bp_macro_catalog IS
    '宏观序列目录与口径：记录来源 URL、显示名、频率、单位、时区及时间/修订约定。';
COMMENT ON COLUMN public.bp_macro_catalog.series_code IS
    '序列代码，主键，与 bp_macro_observation.series_code 对应。';
COMMENT ON COLUMN public.bp_macro_catalog.display_name IS
    '用于展示的中文名称。';
COMMENT ON COLUMN public.bp_macro_catalog.source IS
    '采集来源标识，与观测表 source 对应；派生序列为 derived。';
COMMENT ON COLUMN public.bp_macro_catalog.source_url IS
    '来源端点 URL；派生序列可为 NULL。';
COMMENT ON COLUMN public.bp_macro_catalog.provenance IS
    '来源/推导出处说明，记录端点或生成方式，不表示数据权利授权。';
COMMENT ON COLUMN public.bp_macro_catalog.frequency IS
    '频率：daily、weekly、monthly 或 derived。';
COMMENT ON COLUMN public.bp_macro_catalog.unit IS
    '单位口径，与 bp_macro_observation.unit 一致。';
COMMENT ON COLUMN public.bp_macro_catalog.timezone IS
    '数据发布或统计所属时区（IANA 名称）；API 数据按原始日期保存。';
COMMENT ON COLUMN public.bp_macro_catalog.conventions IS
    '采集、缺失、负值、修订与发布时间约定；明确 published_at 未知时为 NULL。';
COMMENT ON COLUMN public.bp_macro_catalog.is_derived IS
    '是否为视图派生序列；派生序列不写入原始观测表。';
COMMENT ON COLUMN public.bp_macro_catalog.updated_at IS
    '目录最近更新时间。';

CREATE TABLE IF NOT EXISTS public.bp_macro_ingest_checkpoint (
    source text NOT NULL,
    range_start date NOT NULL,
    range_end date NOT NULL,
    chunk_start date NOT NULL,
    chunk_end date NOT NULL,
    status text NOT NULL CHECK (status IN ('done', 'failed')),
    rows_written integer NOT NULL DEFAULT 0,
    error_code text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT bp_macro_ingest_checkpoint_pk
        PRIMARY KEY (source, range_start, range_end, chunk_start, chunk_end)
);

COMMENT ON TABLE public.bp_macro_ingest_checkpoint IS
    '历史分块抓取检查点：按来源与请求日期区间记录每块状态，失败后可跳过已完成块续跑。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.source IS
    '数据源标识。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.range_start IS
    '本次请求覆盖区间起始日。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.range_end IS
    '本次请求覆盖区间结束日。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.chunk_start IS
    '当前分块起始日。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.chunk_end IS
    '当前分块结束日。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.status IS
    '分块状态：done 已完成、failed 失败待重试。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.rows_written IS
    '该分块实际写入的新版本数（被相邻去重抑制的不计）。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.error_code IS
    '失败时的有限错误码；不保存响应体或连接串。';
COMMENT ON COLUMN public.bp_macro_ingest_checkpoint.updated_at IS
    '检查点最近更新时间。';

CREATE OR REPLACE VIEW ads.macro_history AS
WITH latest_raw AS (
    SELECT DISTINCT ON (series_code, trade_date, source)
           series_code, trade_date, value, unit, source, observed_at, published_at
      FROM public.bp_macro_observation
     ORDER BY series_code, trade_date, source, observed_at DESC
),
latest_series AS (
    SELECT DISTINCT ON (series_code, trade_date)
           series_code, trade_date, value, unit, source, observed_at, published_at
      FROM latest_raw
     ORDER BY series_code, trade_date, observed_at DESC, source
),
pivoted AS (
    SELECT trade_date,
           MAX(value) FILTER (WHERE series_code = 'us_10y_yield') AS us10,
           MAX(observed_at) FILTER (WHERE series_code = 'us_10y_yield') AS us10_obs,
           MAX(value) FILTER (WHERE series_code = 'us_2y_yield') AS us2,
           MAX(observed_at) FILTER (WHERE series_code = 'us_2y_yield') AS us2_obs,
           MAX(value) FILTER (WHERE series_code = 'cn_10y_yield') AS cn10,
           MAX(observed_at) FILTER (WHERE series_code = 'cn_10y_yield') AS cn10_obs,
           MAX(value) FILTER (WHERE series_code = 'cn_2y_yield') AS cn2,
           MAX(observed_at) FILTER (WHERE series_code = 'cn_2y_yield') AS cn2_obs,
           MAX(value) FILTER (WHERE series_code = 'cn_3y_yield') AS cn3,
           MAX(observed_at) FILTER (WHERE series_code = 'cn_3y_yield') AS cn3_obs,
           MAX(value) FILTER (WHERE series_code = 'cn_aaa_3y_yield') AS aaa3,
           MAX(observed_at) FILTER (WHERE series_code = 'cn_aaa_3y_yield') AS aaa3_obs,
           MAX(value) FILTER (WHERE series_code = 'us_10y_real_yield') AS us10_real,
           MAX(observed_at) FILTER (WHERE series_code = 'us_10y_real_yield') AS us10_real_obs
      FROM latest_series
     GROUP BY trade_date
),
derived AS (
    SELECT 'us_10y_2y_spread'::text AS series_code,
           trade_date,
           (us10 - us2) AS value,
           'pp'::text AS unit,
           'derived'::text AS source,
           GREATEST(us10_obs, us2_obs) AS observed_at,
           NULL::timestamptz AS published_at
      FROM pivoted
     WHERE us10 IS NOT NULL AND us2 IS NOT NULL
    UNION ALL
    SELECT 'cn_10y_2y_spread'::text,
           trade_date,
           (cn10 - cn2),
           'pp'::text,
           'derived'::text,
           GREATEST(cn10_obs, cn2_obs),
           NULL::timestamptz
      FROM pivoted
     WHERE cn10 IS NOT NULL AND cn2 IS NOT NULL
    UNION ALL
    SELECT 'cn_us_10y_spread'::text,
           trade_date,
           (cn10 - us10),
           'pp'::text,
           'derived'::text,
           GREATEST(cn10_obs, us10_obs),
           NULL::timestamptz
      FROM pivoted
     WHERE cn10 IS NOT NULL AND us10 IS NOT NULL
    UNION ALL
    SELECT 'cn_aaa_3y_spread_bp'::text,
           trade_date,
           ((aaa3 - cn3) * 100),
           'bp'::text,
           'derived'::text,
           GREATEST(aaa3_obs, cn3_obs),
           NULL::timestamptz
      FROM pivoted
     WHERE aaa3 IS NOT NULL AND cn3 IS NOT NULL
    UNION ALL
    SELECT 'us_10y_breakeven'::text,
           trade_date,
           (us10 - us10_real),
           'pp'::text,
           'derived'::text,
           GREATEST(us10_obs, us10_real_obs),
           NULL::timestamptz
      FROM pivoted
     WHERE us10 IS NOT NULL AND us10_real IS NOT NULL
)
SELECT series_code, trade_date, value, unit, source, observed_at, published_at
  FROM latest_raw
UNION ALL
SELECT series_code, trade_date, value, unit, source, observed_at, published_at
  FROM derived;

COMMENT ON VIEW ads.macro_history IS
    '宏观序列历史（每个序列/交易日/来源取最新版本）+ 同日派生利差；接口列：series_code, trade_date, value, unit, source, observed_at, published_at。';
COMMENT ON COLUMN ads.macro_history.series_code IS
    '序列代码（含派生利差代码）。';
COMMENT ON COLUMN ads.macro_history.trade_date IS
    '交易日或统计日期。';
COMMENT ON COLUMN ads.macro_history.value IS
    '观测值或派生值；派生值只使用同一交易日原始观测。';
COMMENT ON COLUMN ads.macro_history.unit IS
    '单位：%、pp、bp、USD millions、USD billions 或 ratio。';
COMMENT ON COLUMN ads.macro_history.source IS
    '来源标识；派生行为 derived。';
COMMENT ON COLUMN ads.macro_history.observed_at IS
    '该版本已知时间；派生行取参与计算版本的最大 observed_at，不向更早时间回填。';
COMMENT ON COLUMN ads.macro_history.published_at IS
    '来源明确发布时间或 NULL；派生行恒为 NULL。';

CREATE OR REPLACE VIEW ads.macro_latest AS
SELECT DISTINCT ON (series_code, source)
       series_code, trade_date, value, unit, source, observed_at, published_at
  FROM ads.macro_history
 ORDER BY series_code, source, trade_date DESC, observed_at DESC;

COMMENT ON VIEW ads.macro_latest IS
    '各序列/来源最新交易日的观测（含同期派生利差）。';

CREATE OR REPLACE FUNCTION ads.macro_as_of(p_as_of timestamptz)
RETURNS TABLE (
    series_code text,
    trade_date date,
    value numeric,
    unit text,
    source text,
    observed_at timestamptz,
    published_at timestamptz
)
LANGUAGE sql
STABLE
AS $$
    WITH cutoff AS (
        SELECT COALESCE(p_as_of, now()) AS ts
    ),
    asof_raw AS (
        SELECT DISTINCT ON (o.series_code, o.trade_date, o.source)
               o.series_code, o.trade_date, o.value, o.unit, o.source,
               o.observed_at, o.published_at
          FROM public.bp_macro_observation AS o
          CROSS JOIN cutoff AS c
         WHERE o.observed_at <= c.ts
         ORDER BY o.series_code, o.trade_date, o.source, o.observed_at DESC
    ),
    latest_series AS (
        SELECT DISTINCT ON (series_code, trade_date)
               series_code, trade_date, value, unit, source, observed_at, published_at
          FROM asof_raw
         ORDER BY series_code, trade_date, observed_at DESC, source
    ),
    pivoted AS (
        SELECT trade_date,
               MAX(value) FILTER (WHERE series_code = 'us_10y_yield') AS us10,
               MAX(observed_at) FILTER (WHERE series_code = 'us_10y_yield') AS us10_obs,
               MAX(value) FILTER (WHERE series_code = 'us_2y_yield') AS us2,
               MAX(observed_at) FILTER (WHERE series_code = 'us_2y_yield') AS us2_obs,
               MAX(value) FILTER (WHERE series_code = 'cn_10y_yield') AS cn10,
               MAX(observed_at) FILTER (WHERE series_code = 'cn_10y_yield') AS cn10_obs,
               MAX(value) FILTER (WHERE series_code = 'cn_2y_yield') AS cn2,
               MAX(observed_at) FILTER (WHERE series_code = 'cn_2y_yield') AS cn2_obs,
               MAX(value) FILTER (WHERE series_code = 'cn_3y_yield') AS cn3,
               MAX(observed_at) FILTER (WHERE series_code = 'cn_3y_yield') AS cn3_obs,
               MAX(value) FILTER (WHERE series_code = 'cn_aaa_3y_yield') AS aaa3,
               MAX(observed_at) FILTER (WHERE series_code = 'cn_aaa_3y_yield') AS aaa3_obs,
               MAX(value) FILTER (WHERE series_code = 'us_10y_real_yield') AS us10_real,
               MAX(observed_at) FILTER (WHERE series_code = 'us_10y_real_yield') AS us10_real_obs
          FROM latest_series
         GROUP BY trade_date
    ),
    derived AS (
        SELECT 'us_10y_2y_spread'::text AS series_code,
               trade_date,
               (us10 - us2) AS value,
               'pp'::text AS unit,
               'derived'::text AS source,
               GREATEST(us10_obs, us2_obs) AS observed_at,
               NULL::timestamptz AS published_at
          FROM pivoted
         WHERE us10 IS NOT NULL AND us2 IS NOT NULL
        UNION ALL
        SELECT 'cn_10y_2y_spread'::text,
               trade_date,
               (cn10 - cn2),
               'pp'::text,
               'derived'::text,
               GREATEST(cn10_obs, cn2_obs),
               NULL::timestamptz
          FROM pivoted
         WHERE cn10 IS NOT NULL AND cn2 IS NOT NULL
        UNION ALL
        SELECT 'cn_us_10y_spread'::text,
               trade_date,
               (cn10 - us10),
               'pp'::text,
               'derived'::text,
               GREATEST(cn10_obs, us10_obs),
               NULL::timestamptz
          FROM pivoted
         WHERE cn10 IS NOT NULL AND us10 IS NOT NULL
        UNION ALL
        SELECT 'cn_aaa_3y_spread_bp'::text,
               trade_date,
               ((aaa3 - cn3) * 100),
               'bp'::text,
               'derived'::text,
               GREATEST(aaa3_obs, cn3_obs),
               NULL::timestamptz
          FROM pivoted
         WHERE aaa3 IS NOT NULL AND cn3 IS NOT NULL
        UNION ALL
        SELECT 'us_10y_breakeven'::text,
               trade_date,
               (us10 - us10_real),
               'pp'::text,
               'derived'::text,
               GREATEST(us10_obs, us10_real_obs),
               NULL::timestamptz
          FROM pivoted
         WHERE us10 IS NOT NULL AND us10_real IS NOT NULL
    ),
    all_rows AS (
        SELECT series_code, trade_date, value, unit, source, observed_at, published_at
          FROM asof_raw
        UNION ALL
        SELECT series_code, trade_date, value, unit, source, observed_at, published_at
          FROM derived
    )
    SELECT series_code, trade_date, value, unit, source, observed_at, published_at
      FROM all_rows;
$$;

COMMENT ON FUNCTION ads.macro_as_of(timestamptz) IS
    '按给定时间点选择当时已知的最新版本（仅 observed_at <= 参数），不读取未来修订；派生利差使用当时可用的同日观测，observed_at 取参与版本最大值。';

CREATE OR REPLACE FUNCTION public.bp_macro_as_of(p_as_of timestamptz)
RETURNS TABLE (
    series_code text,
    trade_date date,
    value numeric,
    unit text,
    source text,
    observed_at timestamptz,
    published_at timestamptz
)
LANGUAGE sql
STABLE
AS $$
    SELECT series_code, trade_date, value, unit, source, observed_at, published_at
      FROM ads.macro_as_of(p_as_of);
$$;

COMMENT ON FUNCTION public.bp_macro_as_of(timestamptz) IS
    'ads.macro_as_of 的 public 包装，便于仪表盘或调度器按同一接口调用。';
