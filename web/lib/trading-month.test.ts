import { describe, expect, it } from "vitest";
import {
  CALENDAR_MAX_ISO,
  CALENDAR_MAX_YEAR,
  CALENDAR_MIN_ISO,
  CALENDAR_MIN_YEAR,
  buildMonthView,
  buildMonthWeeks,
  classifyCalendarDay,
  daysInMonth,
  isCalendarNavKey,
  isLeapYear,
  isWithinCalendarRange,
  moveCalendarDate,
  normalizeDateOnly,
  shiftYearMonth,
  summarizeMonth,
  toCalendarRecordMap,
  weekdayIndex,
  type CalendarDayRecord,
} from "./trading-month";

describe("date-only mapping (timezone-safe)", () => {
  it("normalizes date-only and timestamp prefixes without shifting days", () => {
    expect(normalizeDateOnly("2027-01-01")).toBe("2027-01-01");
    expect(normalizeDateOnly("2027-01-01T23:30:00-08:00")).toBe("2027-01-01");
    expect(normalizeDateOnly("2027-01-01 00:00:00")).toBe("2027-01-01");
    expect(normalizeDateOnly("2027/1/5")).toBe("2027-01-05");
    expect(normalizeDateOnly("2027-02-29")).toBeNull();
    expect(normalizeDateOnly("not-a-date")).toBeNull();
  });

  it("maps weekdays Monday=0 through Sunday=6", () => {
    expect(weekdayIndex("2027-01-01")).toBe(4); // Friday
    expect(weekdayIndex("2027-01-02")).toBe(5); // Saturday
    expect(weekdayIndex("2027-01-03")).toBe(6); // Sunday
    expect(weekdayIndex("2027-01-04")).toBe(0); // Monday
  });
});

describe("leap year and month lengths", () => {
  it("handles Gregorian leap years", () => {
    expect(isLeapYear(2024)).toBe(true);
    expect(isLeapYear(2028)).toBe(true);
    expect(isLeapYear(2027)).toBe(false);
    expect(isLeapYear(1900)).toBe(false);
    expect(isLeapYear(2000)).toBe(true);
    expect(daysInMonth(2024, 2)).toBe(29);
    expect(daysInMonth(2027, 2)).toBe(28);
    expect(daysInMonth(2028, 2)).toBe(29);
    expect(daysInMonth(2024, 4)).toBe(30);
  });

  it("builds February 2024 grid across the leap day", () => {
    const weeks = buildMonthWeeks(2024, 2);
    const cells = weeks.flat().filter(Boolean);
    expect(weeks.every((week) => week.length === 7)).toBe(true);
    expect(cells).toHaveLength(29);
    expect(cells[28]?.date).toBe("2024-02-29");
  });
});

describe("month grid and 2027 support", () => {
  it("includes 2027 but rejects 2028 and earlier than 2019", () => {
    expect(CALENDAR_MIN_YEAR).toBe(2019);
    expect(CALENDAR_MAX_YEAR).toBe(2027);
    expect(CALENDAR_MIN_ISO).toBe("2019-01-01");
    expect(CALENDAR_MAX_ISO).toBe("2027-12-31");
    expect(isWithinCalendarRange("2027-12-31")).toBe(true);
    expect(isWithinCalendarRange(CALENDAR_MAX_ISO)).toBe(true);
    expect(isWithinCalendarRange("2028-01-01")).toBe(false);
    expect(isWithinCalendarRange("2018-12-31")).toBe(false);
  });

  it("builds 2027 February and March grids with Monday-first mapping", () => {
    const feb = buildMonthWeeks(2027, 2);
    expect(feb).toHaveLength(4);
    expect(feb[0]?.[0]?.date).toBe("2027-02-01");
    expect(feb[3]?.[6]?.date).toBe("2027-02-28");

    const mar = buildMonthWeeks(2027, 3);
    expect(mar).toHaveLength(5);
    expect(mar[0]?.[0]?.date).toBe("2027-03-01");
    expect(mar[4]?.[2]?.date).toBe("2027-03-31");
  });

  it("shifts year/month across boundaries", () => {
    expect(shiftYearMonth(2027, 12, 1)).toEqual({ year: 2028, month: 1 });
    expect(shiftYearMonth(2027, 1, -1)).toEqual({ year: 2026, month: 12 });
    expect(shiftYearMonth(2019, 1, -1)).toEqual({ year: 2018, month: 12 });
  });
});

describe("day status, holidays and uncertainty", () => {
  it("marks official trading and official closed weekdays distinctly", () => {
    expect(
      classifyCalendarDay("2027-03-17", { is_trading: true, confidence: "official" }),
    ).toBe("trading");
    expect(
      classifyCalendarDay("2027-03-17", { is_trading: false, confidence: "official" }),
    ).toBe("closed");
  });

  it("marks weekends separately and never treats missing weekdays as trading", () => {
    expect(classifyCalendarDay("2027-03-20", null)).toBe("weekend");
    expect(classifyCalendarDay("2027-03-21", null)).toBe("weekend");
    expect(classifyCalendarDay("2027-03-17", null)).toBe("uncertain");
    expect(
      classifyCalendarDay("2027-03-17", { is_trading: true, confidence: "estimated" }),
    ).toBe("uncertain");
    expect(
      classifyCalendarDay("2027-03-17", { is_trading: false, confidence: "custom" }),
    ).toBe("uncertain");
  });

  it("normalizes API rows and drops invalid or unknown-confidence data", () => {
    const map = toCalendarRecordMap([
      { date: "2027-03-17T00:00:00", is_trading: true, confidence: "official" },
      { date: "2027-03-18", is_trading: false, confidence: "estimated" },
      { date: "2027-03-19", is_trading: true, confidence: "bogus" },
      { date: "2027-02-30", is_trading: true, confidence: "official" },
      { date: "2027-03-20", is_trading: "yes", confidence: "official" },
    ]);

    expect(Object.keys(map).sort()).toEqual(["2027-03-17", "2027-03-18"]);
    expect(map["2027-03-17"]).toEqual({
      date: "2027-03-17",
      is_trading: true,
      confidence: "official",
    });
    expect(map["2027-03-18"]?.confidence).toBe("estimated");
  });

  it("summarizes mocked holiday, weekend and missing weekday counts", () => {
    const map: Record<string, CalendarDayRecord> = {};
    for (let day = 1; day <= 28; day += 1) {
      const date = `2027-02-${String(day).padStart(2, "0")}`;
      if (date === "2027-02-17") continue; // mocked missing weekday
      const isWeekend = weekdayIndex(date) >= 5;
      const isTrading = !isWeekend && date !== "2027-02-10"; // mocked official holiday
      map[date] = { date, is_trading: isTrading, confidence: "official" };
    }

    const days = buildMonthView(2027, 2, map, "2027-02-01");
    const summary = summarizeMonth(days);

    expect(summary).toEqual({
      total: 28,
      trading: 18,
      closed: 1,
      weekend: 8,
      uncertain: 1,
      official: 27,
    });

    const missing = days.find((day) => day.date === "2027-02-17");
    expect(missing?.status).toBe("uncertain");
    expect(missing?.isTrading).toBeNull();

    const holiday = days.find((day) => day.date === "2027-02-10");
    expect(holiday?.status).toBe("closed");
    expect(holiday?.isTrading).toBe(false);

    expect(days[0]?.isToday).toBe(true);
    expect(days[1]?.isFuture).toBe(true);
  });
});

describe("keyboard navigation", () => {
  it("recognizes calendar nav keys only", () => {
    expect(isCalendarNavKey("ArrowLeft")).toBe(true);
    expect(isCalendarNavKey("PageDown")).toBe(true);
    expect(isCalendarNavKey("Enter")).toBe(false);
  });

  it("moves across months, clamps leap-day transitions and stops at range bounds", () => {
    expect(moveCalendarDate("2027-03-01", "ArrowLeft")).toBe("2027-02-28");
    expect(moveCalendarDate("2027-02-28", "ArrowRight")).toBe("2027-03-01");
    expect(moveCalendarDate("2027-03-17", "ArrowUp")).toBe("2027-03-10");
    expect(moveCalendarDate("2027-03-17", "ArrowDown")).toBe("2027-03-24");
    expect(moveCalendarDate("2027-03-17", "Home")).toBe("2027-03-15");
    expect(moveCalendarDate("2027-03-17", "End")).toBe("2027-03-21");
    expect(moveCalendarDate("2024-03-31", "PageUp")).toBe("2024-02-29");
    expect(moveCalendarDate("2024-02-29", "PageDown")).toBe("2024-03-29");
    expect(moveCalendarDate("2027-12-31", "ArrowRight")).toBe("2027-12-31");
    expect(moveCalendarDate("2027-12-31", "PageDown")).toBe("2027-12-31");
    expect(moveCalendarDate("2019-01-01", "ArrowLeft")).toBe("2019-01-01");
  });
});
