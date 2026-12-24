"""Enforce point-in-time A-share data and expose source-derived report metrics."""
from pathlib import Path
import sys


HELPERS = '''
_ABB_ANALYSIS_DATE = ContextVar("abb_analysis_date", default=None)


@contextlib.contextmanager
def abb_analysis_date(trade_date):
    token = _ABB_ANALYSIS_DATE.set(date.fromisoformat(trade_date))
    try:
        yield
    finally:
        _ABB_ANALYSIS_DATE.reset(token)


def _analysis_date_error(value):
    bound = _ABB_ANALYSIS_DATE.get()
    if value is None or value == "":
        return f"Analysis date required: use a date no later than {bound}." if bound else None
    try:
        requested = date.fromisoformat(str(value))
    except ValueError:
        return "Invalid analysis date; use YYYY-MM-DD."
    if requested.isoformat() != str(value):
        return "Invalid analysis date; use YYYY-MM-DD."
    if bound and requested > bound:
        return f"Unavailable: requested date {requested} is after the analysis date {bound}."
    if requested > _market_today():
        return f"Unavailable: requested future date {requested}."
    return None


def _snapshot_unavailable(code, curr_date, fields, alternative=""):
    error = _analysis_date_error(curr_date)
    if error:
        return error
    if _is_historical(curr_date):
        return (
            f"Historical data unavailable for {code} as of {curr_date}: {fields}. "
            "The vendor supplies only a current snapshot, with no historical vintage. "
            "No current snapshot values are returned. Treat these fields as unavailable "
            "and do not estimate or use current values in the historical decision."
            + (f" {alternative}" if alternative else "")
        )
    return None


def _finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _relative_change(current, previous):
    current = _finite_number(current)
    previous = _finite_number(previous)
    if current is None or previous is None or previous == 0:
        return None
    return (current / previous - 1) * 100


def _metric_value(value, decimals=2, suffix=""):
    if value is None:
        return "N/A (data unavailable)"
    return f"{value:,.{decimals}f}{suffix}"


def _ohlcv_summary(rows, start_date, end_date):
    """Calculate dated metrics from actual observations at or before the cutoff."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    dated = {}
    for row in rows:
        day = date.fromisoformat(str(row["Date"])[:10])
        if day <= end:
            dated[day] = row
    days = sorted(dated)
    if not days:
        return "# Source-derived metrics: N/A (no observations at cutoff)"
    latest = days[-1]
    close = _finite_number(dated[latest].get("Close"))
    previous = days[-2] if len(days) >= 2 else None
    daily = _relative_change(close, dated[previous].get("Close")) if previous else None
    lines = [
        "# Source-derived metrics (actual observations, use these dated values):",
        f"Latest available trading date: {latest}; requested end date: {end}",
        f"Latest close ({latest}): {_metric_value(close, 2, ' CNY')}",
        f"Daily close-to-close return ({previous} to {latest}): {_metric_value(daily, 6, '%')}",
    ]
    if latest != end:
        lines.append(f"Requested-date close ({end}): N/A (no observation on the requested date)")
    in_window = [day for day in days if day >= start]
    first = in_window[0] if in_window else None
    window_return = (_relative_change(close, dated[first].get("Close"))
                     if first and first != latest else None)
    lines.append(
        f"Requested-window close-to-close return ({first} to {latest}): "
        f"{_metric_value(window_return, 4, '%')}"
    )
    anchor = latest - timedelta(days=30)
    prior = next((day for day in reversed(days) if day <= anchor), None)
    trailing = _relative_change(close, dated[prior].get("Close")) if prior else None
    lines.append(
        f"Trailing 30-calendar-day close-to-close return ({prior} to {latest}; "
        f"baseline at or before {anchor}): {_metric_value(trailing, 4, '%')}"
    )
    averages = {}
    for count in (5, 20):
        selected = days[-count:]
        volumes = [_finite_number(dated[day].get("Volume")) for day in selected]
        average = (sum(volumes) / count if len(volumes) == count
                   and all(value is not None and value >= 0 for value in volumes) else None)
        averages[count] = average
        lines.append(f"{count}-trading-day average volume ({selected[0]} to {latest}): "
                     f"{_metric_value(average, 2)}")
    if all(value is not None for value in averages.values()):
        comparison = ("above" if averages[5] > averages[20] else
                      "below" if averages[5] < averages[20] else "equal to")
        lines.append(f"5-day average volume is {comparison} the 20-day average volume.")
    return "\\n".join(lines)


def _financial_summary(rows, report_type):
    """Label source fields and arithmetic precisely; do not infer absent figures."""
    dated = {}
    for row in rows:
        try:
            period = date.fromisoformat(str(row.get("报告日"))[:10])
        except ValueError:
            continue
        dated[period] = row
    if not dated:
        return "# Source-derived financial metrics: N/A (no dated report)"
    period = max(dated)
    row = dated[period]
    previous = next((item for day, item in dated.items()
                     if day.year == period.year - 1 and day.month == period.month), {})
    lines = [f"# Source-derived financial metrics (report period {period}; amounts in CNY):"]

    def field(label):
        return _finite_number(row.get(label))

    def amount(label, english):
        lines.append(f"{english} ({label}): {_metric_value(field(label))} CNY")

    def growth(label, english):
        change = _relative_change(row.get(label), previous.get(label))
        lines.append(f"{english} YoY ({label}同比, same reporting period prior year): "
                     f"{_metric_value(change, 4, '%')}")

    if report_type == "income":
        for label, english in (
            ("营业总收入", "Total operating revenue"),
            ("营业收入", "Operating revenue"),
            ("归属于母公司所有者的净利润", "Net profit attributable to parent shareholders"),
        ):
            amount(label, english)
            growth(label, english)
        amount("净利润", "Consolidated net profit")
        amount("少数股东损益", "Minority shareholders' profit")
        amount("扣除非经常性损益后的净利润", "Net profit excluding non-recurring items")
        lines.append(f"Basic EPS (基本每股收益, CNY per share, not a percentage): {_metric_value(field('基本每股收益'))}")
        revenue, cost = field("营业收入"), field("营业成本")
        gross_margin = ((revenue - cost) / revenue * 100
                        if revenue is not None and revenue > 0 and cost is not None else None)
        total_revenue, net = field("营业总收入"), field("净利润")
        net_margin = (net / total_revenue * 100
                      if total_revenue is not None and total_revenue > 0 and net is not None else None)
        lines.append(f"Gross profit margin (毛利率; (operating revenue - operating cost) / operating revenue): "
                     f"{_metric_value(gross_margin, 4, '%')}")
        lines.append(f"Net profit margin (净利率; consolidated net profit / total operating revenue): "
                     f"{_metric_value(net_margin, 4, '%')}")
        lines.append("Gross margin and net margin are different measures; use the matching bilingual label and value.")
        lines.append("ROE and operating cash flow ratio require corresponding source data. EPS is not a proxy. "
                     "If cash flow was not retrieved, the ratio is unavailable; this is not evidence of a liquidity issue.")
    elif report_type == "balance":
        for label, english in (
            ("资产总计", "Total assets"),
            ("负债合计", "Total liabilities"),
            ("归属于母公司股东权益合计", "Equity attributable to parent shareholders"),
            ("实收资本(或股本)", "Paid-in capital (share capital)"),
        ):
            amount(label, english)
        assets, liabilities = field("资产总计"), field("负债合计")
        ratio = liabilities / assets * 100 if assets is not None and assets > 0 and liabilities is not None else None
        lines.append(f"Debt-to-asset ratio (资产负债率; total liabilities / total assets): "
                     f"{_metric_value(ratio, 4, '%')}")
    else:
        amount("经营活动产生的现金流量净额", "Net cash flow from operating activities")
        lines.append("Compute a cash-flow-to-profit ratio only with net profit for the same reporting period. "
                     "An unavailable cash flow figure is not evidence of positive or negative liquidity conditions.")
    return "\\n".join(lines)

'''


def patch_dataflows(source: str) -> str:
    def replace(old: str, new: str) -> None:
        nonlocal source
        if source.count(old) != 1:
            raise ValueError(f"Unexpected A-stock source: {old[:90]!r}")
        source = source.replace(old, new, 1)

    replace("import contextlib\n", "import contextlib\nfrom contextvars import ContextVar\n")
    replace("def _snapshot_notice(curr_date: str, what: str) -> str:\n",
            HELPERS + "\ndef _snapshot_notice(curr_date: str, what: str) -> str:\n")
    replace(
        '''    try:
        lines = []
        # 腾讯行情只有"此刻"的 PE/PB/市值，拿不到历史时点值。复盘历史日期时
        # 必须明说，否则模型会把今天的估值写成分析日当天的事实（未来函数）。
        if _is_historical(curr_date):
            lines.append(_snapshot_notice(curr_date, "估值与行情数据"))
''',
        '''    blocked = _snapshot_unavailable(
        code, curr_date, "market price, valuation (PE/PB/market cap), current share structure, "
        "latest financial snapshot, earnings consensus, forward PE and PEG",
        "Use the dated balance sheet, income statement, cash flow and historical K-line tools instead.",
    )
    if blocked:
        return blocked

    try:
        lines = []
''',
    )
    replace(
        '''    try:
        df = _ths_eps_forecast(code)
''',
        '''    blocked = _snapshot_unavailable(code, curr_date, "analyst earnings consensus and forward valuation")
    if blocked:
        return blocked
    try:
        df = _ths_eps_forecast(code)
''',
    )
    replace(
        '''        # 一致预期是"当前"的分析师预测，没有历史时点版本。同上，必须明说。
        if _is_historical(curr_date):
            lines.insert(0, _snapshot_notice(curr_date, "分析师一致预期"))
''',
        "",
    )
    replace(
        '''    lines = [f"# 行业横向对比 | {code} | {trade_date}"]
''',
        '''    blocked = _snapshot_unavailable(code, trade_date, "current industry performance ranking")
    if blocked:
        return blocked
    lines = [f"# 行业横向对比 | {code} | {trade_date}"]
''',
    )
    replace(
        '''    """Get OHLCV stock price data via mootdx."""
    code = _normalize_ticker(symbol)
''',
        '''    """Get OHLCV stock price data via mootdx."""
    code = _normalize_ticker(symbol)
    error = _analysis_date_error(end_date)
    if error:
        return error
''',
    )
    replace("df = _sina_kline_fallback(code, start_date, end_date)", "df = _sina_kline_fallback(code)")
    replace(
        '''    df = df[(df["Date"] >= start_dt) & (df["Date"] <= end_dt)]
''',
        '''    history = df[df["Date"] <= end_dt].sort_values("Date").drop_duplicates("Date", keep="last").copy()
    history["Close"] = history["Close"].round(2)
    df = history[history["Date"] >= start_dt].copy()
''',
    )
    replace("    return header + csv_out\n",
            '''    metrics = _ohlcv_summary(history.to_dict("records"), start_date, end_date)
    return header + metrics + "\\n\\n" + csv_out
''')
    replace(
        '''    """Get technical indicators using stockstats on mootdx OHLCV data."""
    from stockstats import wrap
''',
        '''    """Get technical indicators using stockstats on mootdx OHLCV data."""
    error = _analysis_date_error(curr_date)
    if error:
        return error
    from stockstats import wrap
''',
    )
    replace(
        '''        data = _load_ohlcv_astock(code, curr_date)
        df = wrap(data)
''',
        '''        data = _load_ohlcv_astock(code, curr_date)
        data = data.sort_values("Date").drop_duplicates("Date", keep="last")
        if data.empty:
            return f"No dated OHLCV data for {code} up to {curr_date}."
        df = wrap(data)
''',
    )
    replace(
        '''    """Get stock-specific news via East Money direct API (Sina as fallback)."""
    code = _normalize_ticker(ticker)
''',
        '''    """Get stock-specific news via East Money direct API (Sina as fallback)."""
    code = _normalize_ticker(ticker)
    error = _analysis_date_error(end_date)
    if error:
        return error
''',
    )
    replace(
        '''    """Get China/global financial news via direct HTTP (CLS + Eastmoney)."""
''',
        '''    """Get China/global financial news via direct HTTP (CLS + Eastmoney)."""
    error = _analysis_date_error(curr_date)
    if error:
        return error
''',
    )
    replace(
        '''            f"from {before.strftime('%Y-%m-%d')} to {curr_date}:\\n\\n"
            + "\\n".join(lines)
''',
        '''            f"from {before.strftime('%Y-%m-%d')} to {curr_date}:\\n\\n"
            f"Requested-date value ({curr_date}): {ind_dict.get(curr_date, 'N/A (no observation)')}\\n"
            "Use this value for the requested date; the rows below are historical observations.\\n\\n"
            + "\\n".join(lines)
''',
    )
    for name, title in (("balance", "资产负债表"), ("cashflow", "现金流量表"), ("income", "利润表")):
        old = f'''    try:
        df = _get_financial_report_sina(code, "{title}", freq, curr_date)
'''
        replace(old, f'''    error = _analysis_date_error(curr_date)
    if error:
        return error
    try:
        df = _get_financial_report_sina(code, "{title}", freq, curr_date)
''')
        # Match each statement's return in its own function.
        begin = source.index(f'df = _get_financial_report_sina(code, "{title}"')
        end = source.index("        return header + csv_string", begin)
        source = (source[:end] + f'''        metrics = _financial_summary(df.to_dict("records"), "{name}")
        return header + metrics + "\\n\\n" + csv_string''' +
                  source[end + len("        return header + csv_string"):])
    compile(source, "a_stock.py", "exec")
    return source


def patch_analysts(path: Path) -> None:
    market = path / "market_analyst.py"
    text = market.read_text(encoding="utf-8")
    old = "**风险警示股(ST/*ST)不另设更窄的限制**——主板 ST/*ST 已于 2026-07-06 起由 ±5% 调整为 ±10%，与主板普通股一致；科创板/创业板的 ST/*ST 一直是 ±20%，不因戴帽收窄。"
    assert text.count(old) == 1
    text = text.replace(old, "风险警示股（ST/*ST）的规则可能随日期及交易板块变化，请采用分析日期已生效的规则。")
    old = "3. 调用 get_stock_data 和 get_indicators 时，**look_back_days 参数一律传 {lookback}**（这是用户指定的分析回溯区间，覆盖工具默认值），确保分析覆盖用户想看的时间窗口"
    new = "3. get_stock_data 的 end_date 和 get_indicators 的 curr_date 必须是分析日期。K 线 start_date 应覆盖 {lookback} 个自然日；get_indicators 的 look_back_days 传 {lookback}。汇报工具标明的日期及计算结果，特别是涨跌幅、成交量均值和 Requested-date value，不要从其他日期取值或自行补齐缺失数据。"
    assert text.count(old) == 1
    text = text.replace(old, new)
    compile(text, str(market), "exec")
    market.write_text(text, encoding="utf-8")
    fundamentals = path / "fundamentals_analyst.py"
    text = fundamentals.read_text(encoding="utf-8")
    old = "一致预期没有历史版本，数据层靠它判断是否在复盘历史并给出提示"
    assert text.count(old) == 1
    text = text.replace(old, "一致预期没有历史版本，历史分析时工具会返回不可用，不得自行估算")
    old = "报告末尾附 Markdown 表格汇总关键财务指标和估值水平。"
    assert text.count(old) == 1
    text = text.replace(old, old + "严格使用工具标注的报告期、单位和 Source-derived financial metrics。"
                        "毛利率（Gross profit margin）和净利率（Net profit margin）必须逐项按对应英中文标签引用，不能相互代替。"
                        "每股收益不是百分比。必须先调用现金流量表工具，只有取得同报告期经营现金流和净利润才可计算其比值；"
                        "现金流量表缺失或工具不可用时标注数据缺失，不能由此推断流动性问题。"
                        "缺失估值、预测、ROE、扣非利润或任何其他指标时明确标注数据缺失。")
    compile(text, str(fundamentals), "exec")
    fundamentals.write_text(text, encoding="utf-8")


EVIDENCE_RULE = (
    "\nEvidence discipline (证据约束): Treat the supplied tools and dated research reports as "
    "the factual record. Preserve each figure's exact date, label, unit and sign. A missing "
    "report or unavailable metric is unknown; its absence is not evidence of either favorable "
    "or unfavorable conditions. Do not assert company-specific policy support, subsidies, "
    "sector rotation, Northbound capital flows, hot-money activity, insider selling, lockup "
    "events, market stability, or liquidity concerns unless supported by the dated evidence. "
    "Framework examples and hypothetical risks are not observed events. When evidence is absent, "
    "say it is unavailable. Claims from debates and proposals are not independent source evidence. "
    "If a corresponding native report is unavailable, do not repeat such a claim or use it to "
    "justify the rating. Clearly label conditional reasoning and do not use an unverified condition "
    "as a decision premise. For historical analysis, use only information available on or before "
    "the requested analysis date.\n"
)


EVIDENCE_HELPERS = '''
def abb_report_or_unavailable(report):
    if report is None or not str(report).strip():
        return "N/A (native analyst report unavailable; no factual conclusion can be drawn)."
    return report


def abb_evidence_context(state):
    reports = (
        ("Market", "market_report"),
        ("News", "news_report"),
        ("Fundamentals", "fundamentals_report"),
        ("Social sentiment", "sentiment_report"),
        ("Policy analysis", "policy_report"),
        ("Hot money / capital flow", "hot_money_report"),
        ("Lockup / insider reduction", "lockup_report"),
    )
    return "\\n\\n".join(f"{label}:\\n{abb_report_or_unavailable(state.get(key))}"
                       for label, key in reports)


'''


def patch_evidence(agents: Path) -> None:
    utils = agents / "utils/agent_utils.py"
    text = utils.read_text(encoding="utf-8")
    old = "def get_language_instruction() -> str:\n"
    assert text.count(old) == 1
    text = text.replace(old, f"_ABB_EVIDENCE_RULE = {EVIDENCE_RULE!r}\n\n\n" + EVIDENCE_HELPERS + old)
    old = '''    Returns empty string when English (default), so no extra tokens are used.
    Only applied to user-facing agents (analysts, portfolio manager).
    Internal debate agents stay in English for reasoning quality.
'''
    assert text.count(old) == 1
    text = text.replace(old, '''    Include the factual evidence boundary in each user-facing and manager prompt.
    Preserve the configured response language.
''')
    old = '''    if lang.strip().lower() == "english":
        return ""
    return f" Write your entire response in {lang}."
'''
    assert text.count(old) == 1
    text = text.replace(old, '''    if lang.strip().lower() == "english":
        return _ABB_EVIDENCE_RULE
    return _ABB_EVIDENCE_RULE + f" Write your entire response in {lang}."
''')
    compile(text, str(utils), "exec")
    utils.write_text(text, encoding="utf-8")
    for relative in (
        "researchers/bull_researcher.py",
        "researchers/bear_researcher.py",
        "risk_mgmt/aggressive_debator.py",
        "risk_mgmt/conservative_debator.py",
        "risk_mgmt/neutral_debator.py",
    ):
        path = agents / relative
        text = path.read_text(encoding="utf-8")
        old = "from tradingagents.agents.utils.context import compact_history\n"
        assert text.count(old) == 1
        text = text.replace(old, old + "from tradingagents.agents.utils.agent_utils import _ABB_EVIDENCE_RULE, abb_report_or_unavailable\n")
        for field in ("market_report", "sentiment_report", "news_report", "fundamentals_report"):
            old = f'= state["{field}"]'
            assert text.count(old) == 1
            text = text.replace(old, f'= abb_report_or_unavailable(state.get("{field}"))')
        for field in ("policy_report", "hot_money_report", "lockup_report"):
            old = f'= state.get("{field}", "")'
            assert text.count(old) == 1
            text = text.replace(old, f'= abb_report_or_unavailable(state.get("{field}"))')
        old = "        response = llm.invoke(prompt)\n"
        assert text.count(old) == 1
        text = text.replace(old, "        response = llm.invoke(prompt + _ABB_EVIDENCE_RULE)\n")
        compile(text, str(path), "exec")
        path.write_text(text, encoding="utf-8")

    for relative in ("managers/research_manager.py", "trader/trader.py", "managers/portfolio_manager.py"):
        path = agents / relative
        text = path.read_text(encoding="utf-8")
        old = "from __future__ import annotations\n"
        assert text.count(old) == 1
        text = text.replace(old, old + "\nfrom tradingagents.agents.utils.agent_utils import abb_evidence_context\n")
        if relative == "managers/research_manager.py":
            old = "**Debate History:**\n{history}"
            assert text.count(old) == 1
            text = text.replace(old, "**Primary native analyst evidence:**\n{abb_evidence_context(state)}\n\n" + old)
            old = "Factor in regulatory policy impact, hot money / capital flow dynamics, and lockup expiry / insider reduction risks when synthesising the debate."
            assert text.count(old) == 1
            text = text.replace(old, "Consider regulatory policy, capital flow, and lockup risks only when supported by the available dated native evidence.")
        elif relative == "trader/trader.py":
            start = text.index("        # Collect A-stock specific analyst reports\n")
            end = text.index("\n        messages = [", start)
            text = text[:start] + "        astock_context = abb_evidence_context(state)\n" + text[end:]
            old = '''                    f"Based on a comprehensive analysis by a team of analysts (including market, "
                    f"sentiment, news, fundamentals, policy, capital flow, and lockup/reduction "
                    f"specialists), here is an investment plan for {company_name}.\\n\\n"'''
            assert text.count(old) == 1
            text = text.replace(old, '''                    f"Based on the available native analyst evidence, here is an investment plan for {company_name}.\\n\\n"''')
            old = r'                    + (f"Additional A-Stock Analyst Context:\n{astock_context}\n\n" if astock_context else "")'
            assert text.count(old) == 1
            text = text.replace(old, r'                    + f"Primary native analyst evidence:\n{astock_context}\n\n"')
            old = '''                    "Exchange ±30%. ST/*ST does NOT narrow the band — main-board ST/*ST moved "
                    "from ±5% to ±10% on 2026-07-06, and STAR/ChiNext ST/*ST have always been ±20%\\n"'''
            assert text.count(old) == 1
            text = text.replace(old, '''                    "Exchange ±30%. Use the risk-warning stock (ST/*ST) rules in effect on the analysis date.\\n"''')
            old = '''                    "09:30-11:30 / 13:00-14:57, closing auction 14:57-15:00, after-hours "
                    "fixed-price session 15:05-15:30 (all A-shares since 2026-07-06)\\n"'''
            assert text.count(old) == 1
            text = text.replace(old, '''                    "09:30-11:30 / 13:00-14:57, closing auction 14:57-15:00. After-hours "
                    "sessions depend on market rules in effect on the analysis date.\\n"''')
        else:
            old = "**Context:**\n- Research Manager's investment plan:"
            assert text.count(old) == 1
            text = text.replace(old, "**Primary native analyst evidence:**\n{abb_evidence_context(state)}\n\n" + old)
            old = '''  Risk-warning stocks (ST/*ST) do NOT get a narrower band: since 2026-07-06 main-board
  ST/*ST moved from ±5% to ±10% (same as ordinary main-board shares), and STAR/ChiNext
  ST/*ST have always been ±20%.'''
            assert text.count(old) == 1
            text = text.replace(old, "  Apply the risk-warning stock (ST/*ST) trading rules in effect on the analysis date.")
            old = '''  09:30-11:30 and 13:00-14:57, closing call auction 14:57-15:00. Since 2026-07-06 the
  after-hours fixed-price session (15:05-15:30, traded at the closing price) covers all
  A-shares and ETFs.'''
            assert text.count(old) == 1
            text = text.replace(old, '''  09:30-11:30 and 13:00-14:57, closing call auction 14:57-15:00.
  After-hours sessions depend on market rules in effect on the analysis date.''')
        compile(text, str(path), "exec")
        path.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    root = Path(sys.argv[1])
    dataflow = root / "tradingagents/dataflows/a_stock.py"
    dataflow.write_text(patch_dataflows(dataflow.read_text(encoding="utf-8")), encoding="utf-8")
    patch_analysts(root / "tradingagents/agents/analysts")
    patch_evidence(root / "tradingagents/agents")
