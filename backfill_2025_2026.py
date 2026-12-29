import concurrent.futures
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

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


def fetch_sse_date(stat_date: str, sh_codes: set) -> Tuple[str, Dict[str, float]]:
    url = "http://query.sse.com.cn/commonQuery.do"
    params = {
        "isPagination": "false",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": stat_date,
        "pageHelp.pageSize": 2000,
    }
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, headers=HEADERS_SSE, timeout=15)
            resp.raise_for_status()
            data = resp.json().get("result", [])
            out: Dict[str, float] = {}
            for item in data:
                code = str(item.get("SEC_CODE", "")).strip()
                if code in sh_codes:
                    vol_wan = float(str(item.get("TOT_VOL", "0")).replace(",", ""))
                    if vol_wan > 0:
                        out[code] = vol_wan * 10000.0
            return stat_date, out
        except Exception:
            time.sleep(0.5 * (attempt + 1))
    return stat_date, {}


def fetch_nav_history(code: str, start_compact: str, end_compact: str) -> Tuple[str, Dict[str, float]]:
    nav_map: Dict[str, float] = {}
    for attempt in range(2):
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
            return code, nav_map
        except Exception as exc:
            if attempt == 1:
                print(f"[WARN] {code} NAV failed: {exc}")
            time.sleep(1.0)
    return code, nav_map


def main(start_date: str = "2025-01-01") -> None:
    t0 = time.time()
    init_db()
    base_df = load_baseline()
    sh_codes = set(base_df[base_df["exchange"] == "SH"]["code"])
    sz_codes = set(base_df[base_df["exchange"] == "SZ"]["code"])

    # Load SZ official periodic report anchors from VERIFIED_DATA (authoritative)
    from apply_verified_baseline import VERIFIED_DATA

    sz_anchors: Dict[str, Dict[str, float]] = {}
    for row in VERIFIED_DATA:
        if row["code"] in sz_codes:
            sz_anchors[row["code"]] = {
                "2025-12-31": float(row["total_2025"]),
                "2026-06-30": float(row["total_2026h1"]),
                "2026-09-30": float(row["total_2026q3"]),
            }

    # Check already-stored SSE dates and NAVs so we only fetch what is missing
    conn = sqlite3.connect(DB_PATH)
    existing_df = pd.read_sql_query(
        "SELECT trade_date, code, total_shares, nav FROM etf_daily_metrics",
        conn,
    )
    conn.close()
    sse_shares_by_date: Dict[str, Dict[str, float]] = {}
    nav_by_code: Dict[str, Dict[str, float]] = {}
    for _, r in existing_df.iterrows():
        c = r["code"]
        if c in sh_codes and pd.notna(r["total_shares"]):
            sse_shares_by_date.setdefault(r["trade_date"], {})[c] = float(r["total_shares"])
        if pd.notna(r["nav"]):
            nav_by_code.setdefault(c, {})[r["trade_date"]] = float(r["nav"])

    # 1. Fetch Sina daily bars (all 2025-2026 trading days)
    print(f"1/4 正在拉取 {len(base_df)} 只 ETF 2025-2026 全量日线行情与成交额...")
    hist_by_code: Dict[str, pd.DataFrame] = {}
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

    trade_dates = sorted(all_trade_dates)
    missing_sse_dates = [
        dt for dt in trade_dates if len(sse_shares_by_date.get(dt, {})) < len(sh_codes)
    ]
    print(f"共识别 {len(trade_dates)} 个交易日（{trade_dates[0]} ~ {trade_dates[-1]}），需补抓上交所份额 {len(missing_sse_dates)} 天。")

    # 2. Fetch SSE historical daily shares concurrently (8 workers)
    print(f"2/4 正在并发补抓上交所 {len(sh_codes)} 只宽基 2025-2026 逐日精确总份额...")
    done_cnt = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_sse_date, dt, sh_codes) for dt in missing_sse_dates]
        for fut in concurrent.futures.as_completed(futs):
            dt, res = fut.result()
            if res:
                sse_shares_by_date.setdefault(dt, {}).update(res)
            done_cnt += 1
            if done_cnt % 80 == 0 or done_cnt == len(missing_sse_dates):
                print(f"  SSE 进度: {done_cnt}/{len(missing_sse_dates)} ({time.time() - t0:.1f}s)")

    # 3. Fetch daily NAV histories only for codes missing NAV coverage
    missing_nav_codes = [c for c in base_df["code"] if len(nav_by_code.get(c, {})) < len(trade_dates) - 5]
    print(f"3/4 正在抓取 {len(missing_nav_codes)} 只新增/缺口 ETF 的 2025-2026 每日单位净值...")
    start_compact = start_date.replace("-", "")
    end_compact = datetime.now().strftime("%Y%m%d")
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(fetch_nav_history, c, start_compact, end_compact) for c in missing_nav_codes]
        for fut in concurrent.futures.as_completed(futs):
            c, nmap = fut.result()
            nav_by_code.setdefault(c, {}).update(nmap)
            print(f"  NAV {c}: {len(nav_by_code[c])} 天")

    # Fetch latest SZSE shares
    sz_latest = fetch_szse_etf_shares(sz_codes)
    latest_date = trade_dates[-1]

    # 4. Assemble and persist to SQLite
    print("4/4 正在写入 etf_tracker.db...")
    records: List[Dict] = []
    for _, base in base_df.iterrows():
        code = base["code"]
        exch = base["exchange"]
        sdf = hist_by_code.get(code, pd.DataFrame())
        nmap = nav_by_code.get(code, {})
        anchors = sz_anchors.get(code, {})
        for _, bar in sdf.iterrows():
            dt = str(bar["date"])
            close_p = float(bar["close"])
            amt = float(bar["amount"])
            nv = nmap.get(dt)
            prem = ((close_p - nv) / nv * 100.0) if (nv and nv > 0) else np.nan

            total_sh = np.nan
            src = "PRICE_ONLY"
            if exch == "SH":
                if dt in sse_shares_by_date and code in sse_shares_by_date[dt]:
                    total_sh = sse_shares_by_date[dt][code]
                    src = "SSE_HIST_DIRECT"
            else:
                if dt in anchors:
                    total_sh = anchors[dt]
                    src = "OFFICIAL_REPORT_ANCHOR"
                elif dt == latest_date and code in sz_latest:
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
            SUBSTR(trade_date, 1, 4) AS year,
            COUNT(*) AS total_rows,
            COUNT(DISTINCT trade_date) AS trading_days,
            MIN(trade_date) AS min_date,
            MAX(trade_date) AS max_date,
            SUM(CASE WHEN total_shares IS NOT NULL THEN 1 ELSE 0 END) AS rows_with_shares,
            SUM(CASE WHEN nav IS NOT NULL THEN 1 ELSE 0 END) AS rows_with_nav
        FROM etf_daily_metrics
        GROUP BY SUBSTR(trade_date, 1, 4)
        ORDER BY year
        """,
        conn,
    )
    conn.close()
    print(f"\n=== 2025-2026 全量回补完成（耗时 {time.time() - t0:.1f}s） ===")
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
