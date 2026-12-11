# -*- coding: utf-8 -*-
"""给 Investment.xlsx 的「持仓」表注入 Q/R 风险列（COM 自动化）。

- Q = 近一年年化波动率（252 个日收益，×√252，本币）
- R = Beta（对应基准）（A股/ETF -> 沪深300；港股 -> 恒生；本币）
- 数据来自第 5 个 Power Query bp_risk_metrics -> 隐藏表 BP_Risk
- 幂等：重复运行会重建 BP_Risk 查询并覆盖 Q/R 公式/格式/条件格式

用法:
    python apply_risk_columns.py <Investment.xlsx> [--attach] [--backup=path]
    （token 从工作簿 BP_Config!B3 读取；如需覆盖可传 --token=... --base-url=...）
"""
from __future__ import annotations

import os
import sys

TOKEN = ""
BASE_URL = "https://xushilu.com"
RISK_SHEET = "BP_Risk"
RISK_QUERY = "bp_risk_metrics"
HEADERS = ("近一年年化波动率", "Beta（对应基准）")

M_RISK = '''let
    Config = Excel.CurrentWorkbook(){[Name="BpConfig"]}[Content],
    BaseUrl = Config{0}[Value],
    Token = Config{1}[Value],
    Holdings = Excel.CurrentWorkbook(){[Name="持仓"]}[Content],
    Codes = List.Distinct(List.Transform(Table.Column(Holdings, "代码"), each Text.From(_))),
    Param = Text.Combine(Codes, ","),
    Resp = Web.Contents(BaseUrl & "/api/v1/market/risk", [Headers=[#"Authorization"="Bearer " & Token, #"Accept"="application/json"], Query=[codes=Param, window="252"], ManualStatusHandling={400,401,403,404,422,429,500,502,503,504}]),
    Json = Json.Document(Resp),
    Data = Json[data],
    Table0 = Table.FromList(Data, Splitter.SplitByNothing(), null, null, ExtraValues.Error),
    Expanded = Table.ExpandRecordColumn(Table0, "Column1", {"code","code_raw","market","currency","kind","name","vol_1y","vol_n","beta","beta_n","benchmark","benchmark_name","as_of","benchmark_as_of","basis","status","short_sample","needs_attention"}),
    Typed = Table.TransformColumnTypes(Expanded, {{"as_of", type date}, {"benchmark_as_of", type date}, {"vol_1y", type number}, {"beta", type number}, {"vol_n", Int64.Type}, {"beta_n", Int64.Type}, {"short_sample", type logical}, {"needs_attention", type logical}}),
    Selected = Table.SelectColumns(Typed, {"code_raw","code","vol_1y","beta","benchmark","benchmark_name","vol_n","beta_n","as_of","basis","status","short_sample","needs_attention"})
in
    Selected'''


def get_sheet(wb, name):
    try:
        return wb.Worksheets(name)
    except Exception:
        return None


def drop_sheet(wb, name):
    ws = get_sheet(wb, name)
    if ws is not None:
        ws.Visible = -1
        ws.Delete()


def drop_query(wb, name):
    try:
        wb.Queries(name).Delete()
    except Exception:
        pass


def add_risk_query_table(wb):
    drop_sheet(wb, RISK_SHEET)
    drop_query(wb, RISK_QUERY)
    wb.Queries.Add(RISK_QUERY, M_RISK, "balanced-portfolio " + RISK_QUERY)
    ws = wb.Worksheets.Add()
    ws.Name = RISK_SHEET
    conn = (
        "OLEDB;Provider=Microsoft.Mashup.OleDb.1;Data Source=$Workbook$;Location="
        + RISK_QUERY
        + ';Extended Properties=""'
    )
    qt = ws.QueryTables.Add(Connection=conn, Destination=ws.Range("A1"))
    qt.CommandType = 2  # xlCmdSql
    qt.CommandText = ["SELECT * FROM [" + RISK_QUERY + "]"]
    qt.BackgroundQuery = False
    qt.Name = RISK_QUERY + "_qt"
    qt.Refresh(False)
    qt.RefreshOnFileOpen = True
    qt.EnableRefresh = True
    qt.SaveData = True
    qt.PreserveFormatting = True
    qt.RefreshPeriod = 0
    try:
        for i in range(1, wb.Connections.Count + 1):
            c = wb.Connections(i)
            try:
                if c.Type == 1:
                    c.OLEDBConnection.RefreshOnFileOpen = True
                    c.OLEDBConnection.BackgroundQuery = False
            except Exception:
                pass
    except Exception:
        pass
    return ws


def _read_config(wb):
    global TOKEN, BASE_URL
    cfg = get_sheet(wb, "BP_Config")
    if cfg is None:
        return
    base_url = str(cfg.Range("B2").Value or "").strip()
    token = str(cfg.Range("B3").Value or "").strip()
    if base_url:
        BASE_URL = base_url.rstrip("/")
    if token:
        TOKEN = token


def _ensure_column(hold, lo, name, index_after):
    headers = [lo.ListColumns(i).Name for i in range(1, lo.ListColumns.Count + 1)]
    if name in headers:
        return headers.index(name) + 1
    col = lo.ListColumns.Add()
    col.Name = name
    return lo.ListColumns.Count


def _header_comment(hold, cell, text):
    try:
        hold.Range(cell).ClearComments()
    except Exception:
        pass
    try:
        comment = hold.Range(cell).AddComment(text)
        comment.Shape.TextFrame.AutoSize = True
    except Exception as exc:
        print("comment failed", cell, str(exc)[:120])


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = [a for a in sys.argv[1:] if a.startswith("--")]
    if not args:
        raise SystemExit("用法: python apply_risk_columns.py <Investment.xlsx> [--attach] [--backup=path]")
    file_path = args[0]
    attach = "--attach" in flags
    backup_path = None
    global TOKEN, BASE_URL
    token = ""
    base_url = ""
    for extra in sys.argv[1:]:
        if extra.startswith("--token="):
            token = extra.split("=", 1)[1].strip()
        elif extra.startswith("--base-url="):
            base_url = extra.split("=", 1)[1].strip()
        elif extra.startswith("--backup="):
            backup_path = extra.split("=", 1)[1]

    import win32com.client as win32

    if attach:
        app = win32.GetActiveObject("Excel.Application")
        app.DisplayAlerts = False
        app.AskToUpdateLinks = False
        target = os.path.normcase(os.path.abspath(file_path))
        base_name = os.path.basename(file_path).lower()
        wb = None
        for i in range(1, app.Workbooks.Count + 1):
            candidate = app.Workbooks(i)
            full = str(candidate.FullName or "")
            if os.path.normcase(os.path.abspath(full)) == target or candidate.Name.lower() == base_name:
                wb = candidate
                break
        if wb is None:
            raise SystemExit("workbook not open in Excel: " + file_path)
        if not wb.Saved:
            wb.Save()
    else:
        app = win32.DispatchEx("Excel.Application")
        app.Visible = False
        app.DisplayAlerts = False
        app.AskToUpdateLinks = False
        wb = app.Workbooks.Open(file_path)

    try:
        _read_config(wb)
        if base_url:
            BASE_URL = base_url.rstrip("/")
        if token:
            TOKEN = token
        if not TOKEN:
            raise SystemExit("缺少 token：BP_Config!B3 为空，且未传 --token=")
        if not base_url and get_sheet(wb, "BP_Config") is None:
            BASE_URL = "https://xushilu.com"
        print("workbook:", wb.Name, "base:", BASE_URL, "queries:", wb.Queries.Count)
        try:
            wb.Queries.FastCombine = True
        except Exception as exc:
            print("FastCombine unavailable:", str(exc)[:160])

        if backup_path:
            wb.SaveCopyAs(backup_path)
            print("backup written:", backup_path)

        # 1) BP_Risk 查询表（先建查询，保证 Q/R 刷新时能取到数据）
        ws = add_risk_query_table(wb)
        header = [ws.Cells(1, c).Value for c in range(1, 14)]
        print("risk header:", header)
        if header[0] != "code_raw" or header[2] != "vol_1y" or header[3] != "beta":
            raise RuntimeError("BP_Risk 查询输出列不符合预期: %r" % (header,))

        # 2) 持仓 Q/R 两列
        hold = wb.Worksheets("持仓")
        lo = hold.ListObjects("持仓")
        headers = [lo.ListColumns(i).Name for i in range(1, lo.ListColumns.Count + 1)]
        print("holdings headers before:", headers)
        q_col = _ensure_column(hold, lo, HEADERS[0], None)
        r_col = _ensure_column(hold, lo, HEADERS[1], None)
        if q_col != 17 or r_col != 18:
            raise RuntimeError("Q/R 列位置异常: %s/%s（预期 17/18）" % (q_col, r_col))

        first_row = lo.Range.Row + 1
        last_row = first_row + lo.ListRows.Count - 1
        for row in range(first_row, last_row + 1):
            hold.Cells(row, q_col).Formula = (
                '=IFERROR(IF(ISNUMBER(XLOOKUP($B%d,BP_Risk!$A$2:$A$201,BP_Risk!$C$2:$C$201)),'
                'XLOOKUP($B%d,BP_Risk!$A$2:$A$201,BP_Risk!$C$2:$C$201),""),"")'
                % (row, row)
            )
            hold.Cells(row, r_col).Formula = (
                '=IFERROR(IF(ISNUMBER(XLOOKUP($B%d,BP_Risk!$A$2:$A$201,BP_Risk!$D$2:$D$201)),'
                'XLOOKUP($B%d,BP_Risk!$A$2:$A$201,BP_Risk!$D$2:$D$201),""),"")'
                % (row, row)
            )
            hold.Cells(row, q_col).NumberFormat = '0.00"%"'
            hold.Cells(row, r_col).NumberFormat = "0.00"

        # 3) 条件格式：短样本/陈旧/基准滞后 -> 橙色
        risk_range = hold.Range(hold.Cells(first_row, q_col), hold.Cells(last_row, r_col))
        risk_range.FormatConditions.Delete()
        cf = risk_range.FormatConditions.Add(
            2, None, '=IFERROR(XLOOKUP($B%d,BP_Risk!$A$2:$A$201,BP_Risk!$M$2:$M$201),FALSE)' % first_row
        )
        cf.Interior.Color = 0x00A5FF  # 橙
        cf.Font.Bold = True

        # 4) 表头批注 + 说明
        _header_comment(
            hold,
            "Q1",
            "近一年年化波动率：最近 252 个日收益的 std(ddof=1) × √252；本币（A股/ETF CNY，港股 HKD）。",
        )
        _header_comment(
            hold,
            "R1",
            "Beta（对应基准）：A股/ETF 对沪深300，港股对恒生；本币、252 个共同交易日收益；hfq 为主，hfq 落后 >5 个交易日时用 bfq。",
        )
        note_row = last_row + 2
        hold.Cells(note_row, 1).Value = (
            "说明：现价/行情日期由 Power Query 自动刷新（不复权收盘价）；Q/R 为近一年 252 日年化波动率与"
            "市场匹配 Beta（A股/ETF→沪深300，港股→恒生；本币；hfq 为主/必要时 bfq），样本不足或数据陈旧时橙色高亮。"
            "打开即刷新，也可按 Ctrl+Alt+F5。"
        )
        hold.Cells(note_row, 1).Font.Italic = True
        hold.Cells(note_row, 1).Font.Color = 0x808080

        # 5) 计算、隐藏、保存
        app.CalculateFullRebuild()
        ws.Visible = 0
        hold.Activate()
        wb.Save()
        print("saved; Q/R headers:", hold.Cells(1, q_col).Value, "|", hold.Cells(1, r_col).Value)
        print("Q2:", hold.Cells(first_row, q_col).Value, "R2:", hold.Cells(first_row, r_col).Value)
    finally:
        if not attach:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
            try:
                app.Quit()
            except Exception:
                pass


if __name__ == "__main__":
    main()
