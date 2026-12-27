/**
 * A股交易日历的纯日期工具。
 *
 * 所有 YYYY-MM-DD 都按“日历日期”处理：不通过 new Date("YYYY-MM-DD") 解析
 * （该写法按 UTC 解析，在负时区可能偏移一天），也不从星期几推断交易日。
 */

export const CALENDAR_MIN_YEAR = 2019;
export const CALENDAR_MAX_YEAR = 2027;
export const CALENDAR_MIN_ISO = "2019-01-01";
export const CALENDAR_MAX_ISO = "2027-12-31";

export type CalendarConfidence = "official" | "estimated" | "custom";
export type DayStatus = "trading" | "weekend" | "closed" | "uncertain";

export interface YearMonth {
  year: number;
  month: number;
}

export interface CivilDate extends YearMonth {
  day: number;
}

export interface CalendarDayRecord {
  date: string;
  is_trading: boolean;
  confidence: CalendarConfidence;
  note?: string | null;
}

/** weekday: 0=周一 ... 6=周日 */
export interface MonthCell {
  date: string;
  day: number;
  weekday: number;
}

export interface MonthRange {
  from: string;
  to: string;
  days: number;
  firstWeekday: number;
}

export interface CalendarDayView {
  date: string;
  day: number;
  weekday: number;
  status: DayStatus;
  confidence: CalendarConfidence | null;
  isTrading: boolean | null;
  isWeekend: boolean;
  isFuture: boolean;
  isToday: boolean;
  /** 官方公告来源 / 备注（如 2027 年国办发明电来源链接）；未公布年份为空。 */
  note?: string | null;
}

export interface MonthSummary {
  total: number;
  trading: number;
  closed: number;
  weekend: number;
  uncertain: number;
  official: number;
}

export interface RawCalendarDay {
  date?: unknown;
  is_trading?: unknown;
  confidence?: unknown;
  note?: unknown;
}

export type CalendarNavKey =
  | "ArrowLeft"
  | "ArrowRight"
  | "ArrowUp"
  | "ArrowDown"
  | "Home"
  | "End"
  | "PageUp"
  | "PageDown";

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

export function isLeapYear(year: number): boolean {
  if (!Number.isInteger(year)) return false;
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

export function daysInMonth(year: number, month: number): number {
  if (!Number.isInteger(year) || year < 1 || year > 9999) return 0;
  if (!Number.isInteger(month) || month < 1 || month > 12) return 0;
  if (month === 2) return isLeapYear(year) ? 29 : 28;
  if (month === 4 || month === 6 || month === 9 || month === 11) return 30;
  return 31;
}

export function isValidCivilDate(year: number, month: number, day: number): boolean {
  if (!Number.isInteger(year) || year < 1 || year > 9999) return false;
  if (!Number.isInteger(month) || month < 1 || month > 12) return false;
  if (!Number.isInteger(day) || day < 1) return false;
  return day <= daysInMonth(year, month);
}

export function formatIsoDate(year: number, month: number, day: number): string {
  if (!isValidCivilDate(year, month, day)) {
    throw new RangeError(`Invalid civil date: ${year}-${month}-${day}`);
  }
  return `${String(year).padStart(4, "0")}-${pad2(month)}-${pad2(day)}`;
}

export function parseIsoDate(value: string | null | undefined): CivilDate | null {
  if (typeof value !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (!isValidCivilDate(year, month, day)) return null;
  return { year, month, day };
}

/**
 * 把 date-only / ISO 时间戳前缀 / YYYY/M/D 统一为 YYYY-MM-DD。
 * 时间戳只取日期前缀，不做时区换算。
 */
export function normalizeDateOnly(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const raw = value.trim();
  if (!raw) return null;
  const match = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:$|[T\s])/.exec(raw);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (!isValidCivilDate(year, month, day)) return null;
  return formatIsoDate(year, month, day);
}

export function monthKey(year: number, month: number): string {
  return `${String(year).padStart(4, "0")}-${pad2(month)}`;
}

/** 0=周一 ... 6=周日；非法日期返回 -1。 */
export function weekdayIndex(iso: string): number {
  const civil = parseIsoDate(iso);
  if (!civil) return -1;
  const utc = Date.UTC(civil.year, civil.month - 1, civil.day);
  return (new Date(utc).getUTCDay() + 6) % 7;
}

export function addDaysIso(iso: string, deltaDays: number): string {
  const civil = parseIsoDate(iso);
  if (!civil) return iso;
  const utc = Date.UTC(civil.year, civil.month - 1, civil.day) + deltaDays * 86_400_000;
  const d = new Date(utc);
  return formatIsoDate(d.getUTCFullYear(), d.getUTCMonth() + 1, d.getUTCDate());
}

export function shiftYearMonth(year: number, month: number, deltaMonths: number): YearMonth {
  const total = year * 12 + (month - 1) + deltaMonths;
  const nextYear = Math.floor(total / 12);
  const nextMonth = ((total % 12) + 12) % 12 + 1;
  return { year: nextYear, month: nextMonth };
}

export function clampYearMonth(year: number, month: number): YearMonth {
  const total = year * 12 + (month - 1);
  const min = CALENDAR_MIN_YEAR * 12;
  const max = CALENDAR_MAX_YEAR * 12 + 11;
  const clamped = Math.min(Math.max(total, min), max);
  return { year: Math.floor(clamped / 12), month: (clamped % 12) + 1 };
}

export function isWithinCalendarRange(iso: string): boolean {
  const civil = parseIsoDate(iso);
  if (!civil) return false;
  const normalized = formatIsoDate(civil.year, civil.month, civil.day);
  return normalized >= CALENDAR_MIN_ISO && normalized <= CALENDAR_MAX_ISO;
}

function clampIsoToRange(iso: string): string {
  if (iso < CALENDAR_MIN_ISO) return CALENDAR_MIN_ISO;
  if (iso > CALENDAR_MAX_ISO) return CALENDAR_MAX_ISO;
  return iso;
}

function stepDaysInRange(iso: string, deltaDays: number): string {
  const next = addDaysIso(iso, deltaDays);
  return isWithinCalendarRange(next) ? next : iso;
}

export function addMonthsToIso(iso: string, deltaMonths: number): string {
  const civil = parseIsoDate(iso);
  if (!civil) return iso;
  const target = shiftYearMonth(civil.year, civil.month, deltaMonths);
  const day = Math.min(civil.day, daysInMonth(target.year, target.month));
  return formatIsoDate(target.year, target.month, day);
}

export function monthRange(year: number, month: number): MonthRange {
  const days = daysInMonth(year, month);
  if (days === 0) throw new RangeError(`Invalid month: ${year}-${month}`);
  const from = formatIsoDate(year, month, 1);
  const to = formatIsoDate(year, month, days);
  return { from, to, days, firstWeekday: weekdayIndex(from) };
}

export function buildMonthWeeks(year: number, month: number): (MonthCell | null)[][] {
  const { days, firstWeekday } = monthRange(year, month);
  const padded: (MonthCell | null)[] = Array.from({ length: firstWeekday }, () => null);
  for (let day = 1; day <= days; day += 1) {
    const date = formatIsoDate(year, month, day);
    padded.push({ date, day, weekday: (firstWeekday + day - 1) % 7 });
  }
  while (padded.length % 7 !== 0) padded.push(null);

  const weeks: (MonthCell | null)[][] = [];
  for (let i = 0; i < padded.length; i += 7) {
    weeks.push(padded.slice(i, i + 7));
  }
  return weeks;
}

export function classifyCalendarDay(
  iso: string,
  info?: Pick<CalendarDayRecord, "is_trading" | "confidence"> | null,
): DayStatus {
  const weekday = weekdayIndex(iso);
  if (weekday < 0) return "uncertain";
  const isWeekend = weekday >= 5;

  if (!info) return isWeekend ? "weekend" : "uncertain";

  if (info.confidence === "official") {
    if (info.is_trading) return "trading";
    return isWeekend ? "weekend" : "closed";
  }

  // estimated / custom 均不能作为确定交易日或休市日。
  if (isWeekend && !info.is_trading) return "weekend";
  return "uncertain";
}

export function buildMonthView(
  year: number,
  month: number,
  infoByDate: Readonly<Record<string, CalendarDayRecord>>,
  todayIso?: string | null,
): CalendarDayView[] {
  const total = daysInMonth(year, month);
  if (total === 0) return [];
  const today = normalizeDateOnly(todayIso);
  const view: CalendarDayView[] = [];

  for (let day = 1; day <= total; day += 1) {
    const date = formatIsoDate(year, month, day);
    const info = infoByDate[date] ?? null;
    const status = classifyCalendarDay(date, info);
    const weekday = weekdayIndex(date);
    const confidence = info?.confidence ?? null;
    view.push({
      date,
      day,
      weekday,
      status,
      confidence,
      isTrading:
        status === "trading" ? true : status === "closed" || status === "weekend" ? false : null,
      isWeekend: weekday >= 5,
      isFuture: today !== null && date > today,
      isToday: today === date,
      note: info?.note ?? null,
    });
  }
  return view;
}

export function summarizeMonth(days: readonly CalendarDayView[]): MonthSummary {
  const summary: MonthSummary = {
    total: days.length,
    trading: 0,
    closed: 0,
    weekend: 0,
    uncertain: 0,
    official: 0,
  };
  for (const day of days) {
    switch (day.status) {
      case "trading":
        summary.trading += 1;
        break;
      case "closed":
        summary.closed += 1;
        break;
      case "weekend":
        summary.weekend += 1;
        break;
      case "uncertain":
        summary.uncertain += 1;
        break;
    }
    if (day.confidence === "official") summary.official += 1;
  }
  return summary;
}

export function isCalendarConfidence(value: unknown): value is CalendarConfidence {
  return value === "official" || value === "estimated" || value === "custom";
}

/** 只保留可验证的结构化行；非法/未知置信度数据丢弃，避免误判。 */
export function toCalendarRecordMap(
  days: readonly RawCalendarDay[],
): Record<string, CalendarDayRecord> {
  const map: Record<string, CalendarDayRecord> = {};
  for (const day of days) {
    if (typeof day.date !== "string") continue;
    if (typeof day.is_trading !== "boolean") continue;
    if (!isCalendarConfidence(day.confidence)) continue;
    const iso = normalizeDateOnly(day.date);
    if (!iso) continue;
    const note = typeof day.note === "string" && day.note.trim() ? day.note.trim() : null;
    map[iso] = {
      date: iso,
      is_trading: day.is_trading,
      confidence: day.confidence,
      ...(note ? { note } : {}),
    };
  }
  return map;
}

export function isCalendarNavKey(value: string): value is CalendarNavKey {
  return (
    value === "ArrowLeft" ||
    value === "ArrowRight" ||
    value === "ArrowUp" ||
    value === "ArrowDown" ||
    value === "Home" ||
    value === "End" ||
    value === "PageUp" ||
    value === "PageDown"
  );
}

export function moveCalendarDate(iso: string, key: CalendarNavKey): string {
  const base = normalizeDateOnly(iso);
  if (!base) return iso;
  const weekday = weekdayIndex(base);
  if (weekday < 0) return base;

  switch (key) {
    case "ArrowLeft":
      return stepDaysInRange(base, -1);
    case "ArrowRight":
      return stepDaysInRange(base, 1);
    case "ArrowUp":
      return stepDaysInRange(base, -7);
    case "ArrowDown":
      return stepDaysInRange(base, 7);
    case "Home":
      return clampIsoToRange(addDaysIso(base, -weekday));
    case "End":
      return clampIsoToRange(addDaysIso(base, 6 - weekday));
    case "PageUp": {
      const next = addMonthsToIso(base, -1);
      return isWithinCalendarRange(next) && next !== base ? next : base;
    }
    case "PageDown": {
      const next = addMonthsToIso(base, 1);
      return isWithinCalendarRange(next) && next !== base ? next : base;
    }
  }
  return base;
}
