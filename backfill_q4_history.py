import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Dict

import akshare as ak
import numpy as np
import pandas as pd
import requests

from national_team_etf_monitor import (
    DB_PATH,
    HEADERS_SSE,
    fetch_szse_etf_shares,
    init_db,
    load_baseline,
    save_daily_records,
)


def fetch_sse_shares_for_date(stat_date: str, sh_codes: set) -> Dict[str, float]:
    url = "http://query.sse.com.cn/commonQuery.do"
    params = {
        "isPagination": "false",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": stat_date,
        "pageHelp.pageSize": 2000,
    }
    out: Dict[str, float] = {}
    for attempt in range(2):
        try:
            resp = requests.get(url, params=params, headers=HEADERS_SSE, timeout=15)
            resp.raise_for_status()
            data = resp.json().get("result", [])
            for item in data:
                code = str(item.get("SEC_CODE", "")).strip()
                if code in sh_codes:
                    vol_wan = float(str(item.get("TOT_VOL", "0")).replace(",", ""))
                    if vol_wan > 0:
                        out[code] = vol_wan * 10000.0
            return out
        except Exception as exc:
            if attempt == 1:
                print(f"[WARN] SSE {stat_date} failed: {exc}")
            time.sleep(0.5)
    return out


def main(start_date: str = "2026-09-30") -> None:
    init_db()
    base_df = load_baseline()
    sh_codes = set(base_df[base_df["exchange"] == "SH"]["code"])
    sz_codes = set(base_df[base_df["exchange"] == "SZ"]["code"])

    # Load Q3 official shares for SZ anchors on 2026-09-30
    q3_shares_map = {}
    audit_path = Path("reports/cross_validation_audit.json")
    if audit_path.exists():
        for row in json.loads(audit_path.read_text(encoding="utf-8")):
            q3_shares_map[row["code"]] = float(row["total_2026q3_yi"]) * 1e8

    # 1. Fetch Sina daily bars + Eastmoney daily NAVs for all 15 ETFs
    print("1/3 正在拉取 15 只 ETF 近三个月逐日行情与单位净值...")
    start_compact = start_date.replace("-", "")
    end_compact = datetime.now().strftime("%Y%m%d")
    hist_by_code = {}
    nav_by_code = {}
    all_trade_dates = set()

    for _, row in base_df.iterrows():
        code = row["code"]
        exch = row["exchange"].lower()
        sdf = ak.fund_etf_hist_sina(symbol=f"{exch}{code}")
        sdf = sdf.copy()
        sdf["date"] = sdf["date"].astype(str)
        sdf = sdf[sdf["date"] >= start_date]
        hist_by_code[code] = sdf
        all_trade_dates.update(sdf["date"].tolist())

        nav_map = {}
        try:
            nav_df = ak.fund_exchange_nav_hist_em(
                fund=code, start_date=start_compact, end_date=end_compact
            )
            if not nav_df.empty and "净值日期" in nav_df.columns and "单位净值" in nav_df.columns:
                for _, nr in nav_df.iterrows():
                    dt = str(nr["净值日期"])
                    nv = pd.to_numeric(nr["单位净值"], errors="coerce")
                    if pd.notna(nv) and nv > 0:
                        nav_map[dt] = float(nv)
        except Exception as exc:
            print(f"[WARN] {code} 净值历史抓取失败: {exc}")
        nav_by_code[code] = nav_map
        time.sleep(0.08)

    trade_dates = sorted(all_trade_dates)
    print(f"共识别 {len(trade_dates)} 个交易日（{trade_dates[0]} ~ {trade_dates[-1]}）。")

    # 2. Fetch SSE historical daily shares for every trading day
    print("2/3 正在按交易日抓取上交所 10 只核心宽基逐日精确总份额...")
    sse_shares_by_date: Dict[str, Dict[str, float]] = {}
    for idx, dt in enumerate(trade_dates, 1):
        res = fetch_sse_shares_for_date(dt, sh_codes)
        if res:
            sse_shares_by_date[dt] = res
        if idx % 15 == 0 or idx == len(trade_dates):
            print(f"  SSE 进度: {idx}/{len(trade_dates)} ({dt} -> {len(res)}只)")
        time.sleep(0.08)

    # Latest SZSE shares
    sz_latest = fetch_szse_etf_shares(sz_codes)
    latest_sz_date = trade_dates[-1]

    # 3. Assemble and save into SQLite
    print("3/3 正在组装并写入 etf_tracker.db...")
    records = []
    for _, base in base_df.iterrows():
        code = base["code"]
        exch = base["exchange"]
        sdf = hist_by_code.get(code, pd.DataFrame())
        nav_map = nav_by_code.get(code, {})
        for _, bar in sdf.iterrows():
            dt = str(bar["date"])
            close_p = float(bar["close"])
            amt = float(bar["amount"])
            nv = nav_map.get(dt)
            prem = ((close_p - nv) / nv * 100.0) if (nv and nv > 0) else np.nan

            total_sh = np.nan
            src = "PRICE_ONLY"
            if exch == "SH":
                if dt in sse_shares_by_date and code in sse_shares_by_date[dt]:
                    total_sh = sse_shares_by_date[dt][code]
                    src = "SSE_HIST_DIRECT"
            else:
                if dt == "2026-09-30" and code in q3_shares_map:
                    total_sh = q3_shares_map[code]
                    src = "Q3_OFFICIAL_REPORT"
                elif dt == latest_sz_date and code in sz_latest:
                    total_sh = sz_latest[code][1]
                    src = "EXCHANGE_DIRECT"

            records.append({
                "trade_date": dt,
                "code": code,
                "name": base["name"],
                "index_group": base["index_group"],
                "close_price": close_p,
                "nav": nv if nv is not None else np.nan,
                "premium_rate_pct": prem,
                "amount_yuan": amt,
                "total_shares": total_sh,
                "share_source": src,
            })

    out_df = pd.DataFrame(records)
    save_daily_records(out_df, DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    summary = pd.read_sql_query(
        """
        SELECT
            COUNT(*) AS total_rows,
            COUNT(DISTINCT trade_date) AS days,
            MIN(trade_date) AS min_date,
            MAX(trade_date) AS max_date,
            SUM(CASE WHEN total_shares IS NOT NULL THEN 1 ELSE 0 END) AS rows_with_shares
        FROM etf_daily_metrics
        """,
        conn,
    )
    conn.close()
    print("\n=== etf_tracker.db 回补完成汇总 ===")
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
