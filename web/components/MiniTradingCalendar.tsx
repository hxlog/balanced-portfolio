"use client";

import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  AlertCircle,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  CALENDAR_MAX_ISO,
  CALENDAR_MAX_YEAR,
  CALENDAR_MIN_ISO,
  CALENDAR_MIN_YEAR,
  buildMonthView,
  buildMonthWeeks,
  clampYearMonth,
  formatIsoDate,
  isCalendarNavKey,
  isWithinCalendarRange,
  monthKey,
  monthRange,
  moveCalendarDate,
  normalizeDateOnly,
  parseIsoDate,
  shiftYearMonth,
  summarizeMonth,
  toCalendarRecordMap,
  weekdayIndex,
  type CalendarConfidence,
  type CalendarDayRecord,
  type DayStatus,
  type YearMonth,
} from "@/lib/trading-month";
import { Button } from "./ui/button";

const WEEK_SHORT = ["一", "二", "三", "四", "五", "六", "日"] as const;
const WEEK_LONG = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"] as const;

const STATUS_LABELS: Record<DayStatus, string> = {
  trading: "交易日",
  closed: "休市",
  weekend: "周末",
  uncertain: "待确认",
};

const CONFIDENCE_LABELS: Record<CalendarConfidence, string> = {
  official: "官方",
  estimated: "估计",
  custom: "自定义",
};

const CELL_BASE =
  "group relative flex h-9 min-w-0 flex-col items-center justify-center rounded-md border text-[11px] font-medium leading-none tabular-nums outline-none touch-manipulation motion-safe:transition-colors focus-visible:z-10 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background sm:text-xs";

const STATUS_CLASS: Record<DayStatus, string> = {
  trading:
    "border-sky-500/15 bg-sky-500/[0.06] text-foreground hover:border-sky-500/30 hover:bg-sky-500/10 dark:border-sky-400/15 dark:bg-sky-400/[0.07] dark:hover:bg-sky-400/10",
  weekend:
    "border-transparent bg-transparent text-muted-foreground/55 hover:bg-muted/40 hover:text-muted-foreground",
  closed:
    "border-warning/20 bg-warning/[0.08] text-foreground/75 hover:bg-warning/15 dark:bg-warning/10",
  uncertain:
    "border-dashed border-border bg-background text-muted-foreground hover:bg-muted/40",
};

const LIFE_CLASS =
  "border-sky-500/30 bg-sky-500/15 text-foreground dark:border-sky-400/25 dark:bg-sky-400/15";
const SELECTED_CLASS = "ring-2 ring-primary/70 ring-offset-1 ring-offset-background";

export function MiniTradingCalendar({
  startDate,
  maturityDate,
  valuationDate,
  className = "",
}: {
  startDate?: string;
  maturityDate?: string;
  valuationDate?: string;
  className?: string;
}) {
  const baseId = useId();
  const titleId = `${baseId}-title`;
  const jumpInputId = `${baseId}-jump`;
  const jumpErrorId = `${baseId}-jump-error`;

  const valuationIso = normalizeDateOnly(valuationDate);
  const startIso = normalizeDateOnly(startDate);
  const maturityIso = normalizeDateOnly(maturityDate);

  const [anchor, setAnchor] = useState<YearMonth | null>(() => monthFromIso(valuationDate));
  const [calendarMap, setCalendarMap] = useState<Record<string, CalendarDayRecord>>({});
  const [loadedMonthKey, setLoadedMonthKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [todayStr, setTodayStr] = useState<string | null>(null);
  const [focusedDate, setFocusedDate] = useState<string | null>(() => {
    const iso = normalizeDateOnly(valuationDate);
    return iso && isWithinCalendarRange(iso) ? iso : null;
  });
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [jumpValue, setJumpValue] = useState(() => {
    const iso = normalizeDateOnly(valuationDate);
    return iso && isWithinCalendarRange(iso) ? iso : "";
  });
  const [jumpError, setJumpError] = useState<string | null>(null);

  const pendingFocusRef = useRef<string | null>(null);
  const initializedRef = useRef(false);

  const currentMonthKey = anchor ? monthKey(anchor.year, anchor.month) : null;
  const isLoading =
    loading || (currentMonthKey !== null && loadedMonthKey !== currentMonthKey);

  useEffect(() => {
    setTodayStr(localTodayIso());
  }, []);

  useEffect(() => {
    if (initializedRef.current) return;
    initializedRef.current = true;
    if (monthFromIso(valuationDate)) return;

    const todayIso = localTodayIso();
    const now = new Date();
    const target = clampYearMonth(now.getFullYear(), now.getMonth() + 1);
    const fallback = isWithinCalendarRange(todayIso)
      ? todayIso
      : formatIsoDate(target.year, target.month, 1);

    setAnchor((prev) => prev ?? target);
    setJumpValue((prev) => prev || fallback);
    setFocusedDate((prev) => prev ?? fallback);
  }, [valuationDate]);

  useEffect(() => {
    if (!valuationIso) return;
    const parsed = parseIsoDate(valuationIso);
    if (!parsed) return;

    const target = clampYearMonth(parsed.year, parsed.month);
    setAnchor((prev) =>
      prev && prev.year === target.year && prev.month === target.month ? prev : target,
    );
    pendingFocusRef.current = null;
    setSelectedDate(null);
    setJumpError(null);

    if (isWithinCalendarRange(valuationIso)) {
      setFocusedDate(valuationIso);
      setJumpValue(valuationIso);
    } else {
      setJumpValue("");
    }
  }, [valuationIso]);

  useEffect(() => {
    if (!anchor) return;

    const key = monthKey(anchor.year, anchor.month);
    const { from, to } = monthRange(anchor.year, anchor.month);
    let cancelled = false;

    setLoading(true);
    setError(null);
    setCalendarMap({});

    api
      .otcCalendar(from, to)
      .then((res) => {
        if (cancelled) return;
        const normalized = toCalendarRecordMap(res.days);
        const current: Record<string, CalendarDayRecord> = {};
        for (const [iso, record] of Object.entries(normalized)) {
          if (iso >= from && iso <= to) current[iso] = record;
        }
        setCalendarMap(current);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setCalendarMap({});
        setError(err instanceof Error ? err.message : "未知错误");
      })
      .finally(() => {
        if (cancelled) return;
        setLoadedMonthKey(key);
        setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [anchor, reloadNonce]);

  const weeks = useMemo(
    () => (anchor ? buildMonthWeeks(anchor.year, anchor.month) : []),
    [anchor],
  );

  const view = useMemo(
    () =>
      anchor && !isLoading
        ? buildMonthView(anchor.year, anchor.month, calendarMap, todayStr)
        : [],
    [anchor, isLoading, calendarMap, todayStr],
  );

  const viewByDate = useMemo(
    () => new Map(view.map((day) => [day.date, day])),
    [view],
  );

  const summary = useMemo(() => summarizeMonth(view), [view]);

  const rovingDate = useMemo(() => {
    if (!anchor) return null;
    if (focusedDate && isIsoInMonth(focusedDate, anchor)) return focusedDate;
    return formatIsoDate(anchor.year, anchor.month, 1);
  }, [anchor, focusedDate]);

  const lifeRange = useMemo(() => {
    if (!startIso || !maturityIso) return null;
    return startIso <= maturityIso
      ? { lo: startIso, hi: maturityIso }
      : { lo: maturityIso, hi: startIso };
  }, [startIso, maturityIso]);

  const atMinYear = !anchor || anchor.year <= CALENDAR_MIN_YEAR;
  const atMaxYear = !anchor || anchor.year >= CALENDAR_MAX_YEAR;
  const atMinMonth = !anchor || (anchor.year === CALENDAR_MIN_YEAR && anchor.month === 1);
  const atMaxMonth = !anchor || (anchor.year === CALENDAR_MAX_YEAR && anchor.month === 12);

  const selectedView = selectedDate ? viewByDate.get(selectedDate) ?? null : null;
  const selectedInLife = Boolean(
    selectedView &&
      lifeRange &&
      selectedView.status === "trading" &&
      selectedView.date >= lifeRange.lo &&
      selectedView.date <= lifeRange.hi,
  );
  const selectedMarkers: string[] = [];
  if (selectedView) {
    if (startIso === selectedView.date) selectedMarkers.push("初始观察日");
    if (maturityIso === selectedView.date) selectedMarkers.push("到期观察日");
    if (valuationIso === selectedView.date) selectedMarkers.push("估值日");
  }
  const selectedDetail = selectedView
    ? [
        formatCnDate(selectedView.date),
        STATUS_LABELS[selectedView.status],
        selectedView.confidence ? CONFIDENCE_LABELS[selectedView.confidence] : "无数据",
        ...(selectedView.isFuture ? ["未来日期"] : []),
        ...(selectedInLife ? ["存续期"] : []),
        ...selectedMarkers,
      ].join(" · ")
    : null;

  const coverageLabel = isLoading
    ? "加载中"
    : error && summary.official === 0
      ? "接口异常"
      : summary.official === 0
        ? "待确认"
        : summary.official === summary.total
          ? "官方"
          : "部分官方";

  const coverageClass = cn(
    "inline-flex shrink-0 items-center rounded-full border px-1.5 py-0.5 text-[9px] font-medium leading-none",
    coverageLabel === "加载中" && "border-border text-muted-foreground",
    coverageLabel === "官方" && "border-primary/20 bg-primary/10 text-primary",
    coverageLabel === "接口异常" &&
      "border-destructive/25 bg-destructive/10 text-destructive",
    coverageLabel === "部分官方" && "border-warning/25 bg-warning/10 text-warning",
    coverageLabel === "待确认" && "border-dashed border-warning/25 bg-warning/10 text-warning",
  );

  const focusCell = (iso: string) => {
    pendingFocusRef.current = iso;
    if (typeof document === "undefined") return;
    const el = document.getElementById(dayCellId(baseId, iso));
    if (el) {
      pendingFocusRef.current = null;
      el.focus();
    }
  };

  const selectDate = (iso: string) => {
    pendingFocusRef.current = null;
    setSelectedDate(iso);
    setFocusedDate(iso);
    setJumpValue(iso);
    setJumpError(null);
  };

  const handleCellKeyDown = (
    event: ReactKeyboardEvent<HTMLButtonElement>,
    currentIso: string,
  ) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (!isCalendarNavKey(event.key)) return;
    event.preventDefault();

    const next = moveCalendarDate(currentIso, event.key);
    if (next === currentIso) return;

    const parsed = parseIsoDate(next);
    if (!parsed) return;

    const target = clampYearMonth(parsed.year, parsed.month);
    const monthChanged =
      !anchor || target.year !== anchor.year || target.month !== anchor.month;

    setFocusedDate(next);
    setJumpValue(next);
    setJumpError(null);
    if (monthChanged) {
      setSelectedDate(null);
      setAnchor(target);
    }
    focusCell(next);
  };

  const goToMonth = (target: YearMonth) => {
    const next = clampYearMonth(target.year, target.month);
    if (anchor && anchor.year === next.year && anchor.month === next.month) return;

    const baseFocus = focusedDate && anchor && isIsoInMonth(focusedDate, anchor)
      ? focusedDate
      : rovingDate;
    let nextFocus = formatIsoDate(next.year, next.month, 1);
    if (baseFocus) {
      const parsed = parseIsoDate(baseFocus);
      if (parsed) {
        const days = monthRange(next.year, next.month).days;
        nextFocus = formatIsoDate(next.year, next.month, Math.min(parsed.day, days));
      }
    }

    pendingFocusRef.current = null;
    setAnchor(next);
    setSelectedDate(null);
    setFocusedDate(nextFocus);
    setJumpValue(nextFocus);
    setJumpError(null);
  };

  const handleShiftMonths = (deltaMonths: number) => {
    if (!anchor) return;
    goToMonth(shiftYearMonth(anchor.year, anchor.month, deltaMonths));
  };

  const jumpToIso = (iso: string) => {
    const parsed = parseIsoDate(iso);
    if (!parsed || !isWithinCalendarRange(iso)) return;

    const target = clampYearMonth(parsed.year, parsed.month);
    const sameMonth = Boolean(
      anchor && anchor.year === target.year && anchor.month === target.month,
    );

    setAnchor(target);
    setFocusedDate(iso);
    setSelectedDate(iso);
    setJumpValue(iso);
    setJumpError(null);
    pendingFocusRef.current = iso;

    if (sameMonth && !isLoading && typeof document !== "undefined") {
      const el = document.getElementById(dayCellId(baseId, iso));
      if (el) {
        pendingFocusRef.current = null;
        el.focus();
      }
    }
  };

  const handleJumpSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const iso = normalizeDateOnly(jumpValue);
    if (!iso) {
      setJumpError(`请输入有效日期（${CALENDAR_MIN_YEAR}–${CALENDAR_MAX_YEAR}）`);
      return;
    }
    if (!isWithinCalendarRange(iso)) {
      setJumpError(`仅支持 ${CALENDAR_MIN_YEAR}–${CALENDAR_MAX_YEAR} 年`);
      return;
    }
    jumpToIso(iso);
  };

  useEffect(() => {
    if (isLoading || !anchor) return;
    const target = pendingFocusRef.current;
    if (!target || !isIsoInMonth(target, anchor)) return;
    if (typeof document === "undefined") return;
    const el = document.getElementById(dayCellId(baseId, target));
    if (el) {
      pendingFocusRef.current = null;
      el.focus();
    }
  }, [isLoading, anchor, focusedDate, baseId]);

  return (
    <section
      aria-labelledby={titleId}
      className={cn("min-w-0 rounded-xl border border-border bg-card p-3", className)}
    >
      <div className="flex min-w-0 items-center gap-2">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-sky-500/10 text-primary dark:bg-sky-400/10">
          <CalendarDays className="h-4 w-4" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h2 id={titleId} className="truncate text-sm font-semibold tracking-tight">
              A股交易日历
            </h2>
            <span
              className={coverageClass}
              title="仅 confidence=official 的日期视为确定；缺失或非官方置信度标为待确认"
            >
              {coverageLabel}
            </span>
          </div>
          <p
            className="mt-0.5 line-clamp-2 text-[10px] leading-tight text-muted-foreground"
            aria-live="polite"
            aria-atomic="true"
            title={selectedDetail ?? undefined}
          >
            {selectedDetail ??
              `${CALENDAR_MIN_YEAR}–${CALENDAR_MAX_YEAR} · 不按工作日推断`}
          </p>
          {selectedView?.note ? (
            <p
              className="mt-0.5 line-clamp-1 text-[10px] leading-tight text-muted-foreground"
              title={selectedView.note}
            >
              备注：{selectedView.note}
            </p>
          ) : null}
        </div>
      </div>

      <div className="mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
        <div className="flex shrink-0 items-center gap-0.5" role="group" aria-label="月份导航">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-8 w-8 rounded-lg"
            aria-label="上一年"
            title="上一年"
            disabled={atMinYear}
            onClick={() => handleShiftMonths(-12)}
          >
            <ChevronsLeft className="h-4 w-4" aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-8 w-8 rounded-lg"
            aria-label="上一个月"
            title="上一个月"
            disabled={atMinMonth}
            onClick={() => handleShiftMonths(-1)}
          >
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
          </Button>
          <div
            className="min-w-[5.5rem] px-0.5 text-center text-sm font-semibold tracking-tight tabular-nums"
            aria-live="polite"
            aria-atomic="true"
          >
            {anchor ? `${anchor.year}年${anchor.month}月` : "—"}
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-8 w-8 rounded-lg"
            aria-label="下一个月"
            title="下一个月"
            disabled={atMaxMonth}
            onClick={() => handleShiftMonths(1)}
          >
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-8 w-8 rounded-lg"
            aria-label="下一年"
            title="下一年"
            disabled={atMaxYear}
            onClick={() => handleShiftMonths(12)}
          >
            <ChevronsRight className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>

        <form
          onSubmit={handleJumpSubmit}
          className="flex min-w-[10.5rem] flex-1 items-center justify-end gap-1"
        >
          <label htmlFor={jumpInputId} className="sr-only">
            跳转到日期（{CALENDAR_MIN_YEAR}–{CALENDAR_MAX_YEAR}）
          </label>
          <input
            id={jumpInputId}
            type="date"
            min={CALENDAR_MIN_ISO}
            max={CALENDAR_MAX_ISO}
            step="1"
            value={jumpValue}
            onChange={(event) => {
              setJumpValue(event.target.value);
              setJumpError(null);
            }}
            aria-invalid={jumpError ? true : undefined}
            aria-describedby={jumpError ? jumpErrorId : undefined}
            className="h-8 min-w-[7.5rem] flex-1 rounded-lg border border-border bg-background px-2 text-[11px] font-mono tabular-nums text-foreground outline-none [color-scheme:light] motion-safe:transition-colors hover:border-foreground/20 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background dark:[color-scheme:dark]"
          />
          <Button
            type="submit"
            variant="outline"
            size="sm"
            className="h-8 shrink-0 rounded-lg px-2.5 text-xs"
          >
            跳转
          </Button>
        </form>
      </div>

      {jumpError && (
        <p id={jumpErrorId} role="alert" className="mt-1.5 text-[10px] leading-snug text-destructive">
          {jumpError}
        </p>
      )}

      {error && !isLoading && (
        <div
          role="alert"
          title={error}
          className="mt-2 flex items-start gap-2 rounded-lg border border-destructive/25 bg-destructive/5 px-2.5 py-2 text-[11px] leading-snug text-destructive"
        >
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <p>交易日历加载失败；未获取的日期标为「待确认」，不会按工作日推断。</p>
            <button
              type="button"
              onClick={() => setReloadNonce((n) => n + 1)}
              className="mt-1 inline-flex items-center gap-1 rounded-sm font-medium underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" /> 重试
            </button>
          </div>
        </div>
      )}

      {isLoading ? (
        <div role="status" className="mt-2.5 flex items-center gap-2 text-[11px] text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />
          {anchor ? `正在加载 ${anchor.year}年${anchor.month}月 日历…` : "正在加载交易日历…"}
        </div>
      ) : (
        <div
          className="mt-2.5 flex flex-wrap items-center gap-1"
          role="group"
          aria-label="本月日历统计"
        >
          <SummaryPill
            label="交易日"
            value={summary.trading}
            className="border-sky-500/20 bg-sky-500/10 text-foreground"
          />
          <SummaryPill
            label="休市"
            value={summary.closed}
            className="border-warning/20 bg-warning/10 text-foreground/80"
          />
          <SummaryPill
            label="周末"
            value={summary.weekend}
            className="border-border/70 bg-muted/40 text-muted-foreground"
          />
          <SummaryPill
            label="待确认"
            value={summary.uncertain}
            className="border-dashed border-border bg-background text-muted-foreground"
          />
        </div>
      )}

      <div
        role="grid"
        aria-label={anchor ? `${anchor.year}年${anchor.month}月 A股交易日历` : "A股交易日历"}
        aria-busy={isLoading}
        className="mt-2 flex flex-col gap-1"
      >
        <div role="row" className="grid grid-cols-7 gap-1">
          {WEEK_SHORT.map((label, index) => (
            <div
              key={label}
              role="columnheader"
              aria-label={WEEK_LONG[index]}
              className="text-center text-[10px] font-medium leading-none text-muted-foreground/80"
            >
              {label}
            </div>
          ))}
        </div>

        {weeks.map((week, weekIndex) => (
          <div key={weekIndex} role="row" className="grid grid-cols-7 gap-1">
            {week.map((cell, cellIndex) => {
              if (!cell) {
                return (
                  <div
                    key={`blank-${weekIndex}-${cellIndex}`}
                    role="gridcell"
                    aria-hidden="true"
                    className="h-9"
                  />
                );
              }

              if (isLoading) {
                return (
                  <div
                    key={cell.date}
                    role="gridcell"
                    aria-hidden="true"
                    className="h-9 rounded-md bg-muted/40 motion-safe:animate-pulse"
                  />
                );
              }

              const dayView = viewByDate.get(cell.date);
              if (!dayView) {
                return (
                  <div
                    key={cell.date}
                    role="gridcell"
                    aria-hidden="true"
                    className="h-9"
                  />
                );
              }

              const inLife = Boolean(
                lifeRange &&
                  dayView.status === "trading" &&
                  dayView.date >= lifeRange.lo &&
                  dayView.date <= lifeRange.hi,
              );
              const markers: {
                key: string;
                short: string;
                label: string;
                className: string;
              }[] = [];
              if (startIso === dayView.date) {
                markers.push({
                  key: "start",
                  short: "初",
                  label: "初始观察日",
                  className: "text-success",
                });
              }
              if (maturityIso === dayView.date) {
                markers.push({
                  key: "maturity",
                  short: "到",
                  label: "到期观察日",
                  className: "text-primary",
                });
              }
              if (valuationIso === dayView.date) {
                markers.push({
                  key: "valuation",
                  short: "估",
                  label: "估值日",
                  className: "text-sky-600 dark:text-sky-300",
                });
              }

              const markerLabels = markers.map((marker) => marker.label);
              const confidenceLabel = dayView.confidence
                ? CONFIDENCE_LABELS[dayView.confidence]
                : "无数据";
              const selected = selectedDate === dayView.date;
              const ariaLabel = [
                formatCnDate(dayView.date),
                STATUS_LABELS[dayView.status],
                `置信度：${confidenceLabel}`,
                ...(dayView.isToday ? ["今天"] : []),
                ...(dayView.isFuture ? ["未来日期"] : []),
                ...(inLife ? ["存续期"] : []),
                ...markerLabels,
              ].join("，");

              return (
                <button
                  key={dayView.date}
                  id={dayCellId(baseId, dayView.date)}
                  type="button"
                  role="gridcell"
                  tabIndex={rovingDate === dayView.date ? 0 : -1}
                  aria-selected={selected}
                  aria-current={dayView.isToday ? "date" : undefined}
                  aria-label={ariaLabel}
                  title={[
                    STATUS_LABELS[dayView.status],
                    confidenceLabel,
                    ...(dayView.note ? [dayView.note] : []),
                    ...markerLabels,
                  ].join(" · ")}
                  onClick={() => selectDate(dayView.date)}
                  onFocus={() => setFocusedDate(dayView.date)}
                  onKeyDown={(event) => handleCellKeyDown(event, dayView.date)}
                  className={cn(
                    CELL_BASE,
                    STATUS_CLASS[dayView.status],
                    inLife && LIFE_CLASS,
                    selected && SELECTED_CLASS,
                  )}
                >
                  <span className="leading-none">{dayView.day}</span>
                  {dayView.isToday && (
                    <span
                      className="absolute right-1 top-1 h-1 w-1 rounded-full bg-primary"
                      aria-hidden="true"
                    />
                  )}
                  {markers.length > 0 && (
                    <span
                      className="mt-0.5 flex items-center justify-center gap-0.5 text-[8px] font-semibold leading-none"
                      aria-hidden="true"
                    >
                      {markers.map((marker) => (
                        <span key={marker.key} className={marker.className}>
                          {marker.short}
                        </span>
                      ))}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        ))}
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/60 pt-2 text-[10px] leading-none text-muted-foreground">
        <span className="inline-flex items-center gap-1">
          <span
            className="h-2.5 w-2.5 rounded-sm border border-sky-500/30 bg-sky-500/15 dark:border-sky-400/25 dark:bg-sky-400/15"
            aria-hidden="true"
          />
          存续期
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="h-1.5 w-1.5 rounded-full bg-primary" aria-hidden="true" />
          今日
        </span>
        <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>
            <b className="font-semibold text-success">初</b> 初始观察日
          </span>
          <span>
            <b className="font-semibold text-primary">到</b> 到期观察日
          </span>
          <span>
            <b className="font-semibold text-sky-600 dark:text-sky-300">估</b> 估值日
          </span>
        </span>
        <span className="text-[9px] text-muted-foreground/70">仅官方日历视为确定</span>
      </div>
    </section>
  );
}

function SummaryPill({
  label,
  value,
  className,
}: {
  label: string;
  value: number;
  className?: string;
}) {
  return (
    <span
      aria-label={`${label} ${value} 天`}
      title={`${label}：${value} 天`}
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] leading-none",
        className,
      )}
    >
      {label}
      <strong className="font-mono text-[11px] font-semibold tabular-nums">{value}</strong>
    </span>
  );
}

function monthFromIso(raw?: string | null): YearMonth | null {
  const iso = normalizeDateOnly(raw);
  if (!iso) return null;
  const parsed = parseIsoDate(iso);
  if (!parsed) return null;
  return clampYearMonth(parsed.year, parsed.month);
}

function isIsoInMonth(iso: string, yearMonth: YearMonth): boolean {
  const parsed = parseIsoDate(iso);
  return parsed !== null && parsed.year === yearMonth.year && parsed.month === yearMonth.month;
}

function localTodayIso(): string {
  const now = new Date();
  return formatIsoDate(now.getFullYear(), now.getMonth() + 1, now.getDate());
}

function formatCnDate(iso: string): string {
  const civil = parseIsoDate(iso);
  if (!civil) return iso;
  const weekday = weekdayIndex(iso);
  const weekdayLabel = weekday >= 0 ? WEEK_LONG[weekday] ?? "" : "";
  return `${civil.year}年${civil.month}月${civil.day}日${weekdayLabel ? ` ${weekdayLabel}` : ""}`;
}

function dayCellId(baseId: string, iso: string): string {
  return `${baseId}-day-${iso}`;
}
