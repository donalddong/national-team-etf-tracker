import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import akshare as ak
import numpy as np
import pandas as pd
import requests


DB_PATH = Path("etf_tracker.db")
BASELINE_PATH = Path("baseline_holdings.json")

HEADERS_SSE = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "http://www.sse.com.cn/",
}
HEADERS_SZSE = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://www.szse.cn/",
}


def init_db(db_path: Optional[Path] = None) -> None:
    db_path = db_path or DB_PATH
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS etf_daily_metrics (
            trade_date TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT,
            index_group TEXT,
            close_price REAL,
            nav REAL,
            premium_rate_pct REAL,
            amount_yuan REAL,
            total_shares REAL,
            share_source TEXT,
            updated_at TEXT,
            PRIMARY KEY (trade_date, code)
        )
        """
    )
    conn.commit()
    conn.close()


def save_daily_records(df: pd.DataFrame, db_path: Optional[Path] = None) -> None:
    if df.empty:
        return
    db_path = db_path or DB_PATH
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [
        (
            row["trade_date"],
            row["code"],
            row["name"],
            row["index_group"],
            float(row["close_price"]) if pd.notna(row["close_price"]) else None,
            float(row["nav"]) if pd.notna(row["nav"]) else None,
            float(row["premium_rate_pct"]) if pd.notna(row["premium_rate_pct"]) else None,
            float(row["amount_yuan"]) if pd.notna(row["amount_yuan"]) else None,
            float(row["total_shares"]) if pd.notna(row["total_shares"]) else None,
            row["share_source"],
            now_str,
        )
        for _, row in df.iterrows()
    ]
    cur.executemany(
        """
        INSERT OR REPLACE INTO etf_daily_metrics (
            trade_date, code, name, index_group, close_price, nav,
            premium_rate_pct, amount_yuan, total_shares, share_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()


def fetch_sse_etf_shares(target_codes: set) -> Dict[str, Tuple[str, float]]:
    url = "http://query.sse.com.cn/commonQuery.do"
    params = {
        "isPagination": "false",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "pageHelp.pageSize": 2000,
    }
    result: Dict[str, Tuple[str, float]] = {}
    try:
        resp = requests.get(url, params=params, headers=HEADERS_SSE, timeout=15)
        resp.raise_for_status()
        data = resp.json().get("result", [])
        for item in data:
            code = str(item.get("SEC_CODE", "")).strip()
            if code in target_codes:
                stat_date = str(item.get("STAT_DATE", "")).strip()
                vol_wan = float(str(item.get("TOT_VOL", "0")).replace(",", ""))
                result[code] = (stat_date, vol_wan * 10000.0)
    except Exception as exc:
        print(f"[WARN] 上交所份额直连抓取失败，将尝试回退源: {exc}")
    return result


def fetch_sse_etf_shares_for_date(stat_date: str, target_codes: set) -> Dict[str, float]:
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
                if code in target_codes:
                    vol_wan = float(str(item.get("TOT_VOL", "0")).replace(",", ""))
                    if vol_wan > 0:
                        out[code] = vol_wan * 10000.0
            return out
        except Exception:
            time.sleep(0.5 * (attempt + 1))
    return {}


def fetch_szse_etf_shares(target_codes: set) -> Dict[str, Tuple[str, float]]:
    import concurrent.futures
    import re

    result: Dict[str, Tuple[str, float]] = {}
    today_str = datetime.now().strftime("%Y-%m-%d")

    # 优先使用深交所官方 JSON 接口（含精确统计日期与万份单位，无 xlsx 解析异常）
    url = "https://www.szse.cn/api/report/ShowReport/data"
    try:
        r1 = requests.get(
            url,
            params={"SHOWTYPE": "JSON", "CATALOGID": "1105", "TABKEY": "tab1", "PAGENO": 1, "PAGESIZE": 20},
            headers=HEADERS_SZSE,
            timeout=15,
        )
        r1.raise_for_status()
        p1 = r1.json()
        if p1 and p1[0].get("metadata"):
            meta = p1[0]["metadata"]
            page_count = int(meta.get("pagecount", 60))
            dqgm_col = str(meta.get("cols", {}).get("dqgm", ""))
            m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", dqgm_col)
            stat_date = m_dt.group(1) if m_dt else today_str
            is_wan = "万份" in dqgm_col

            def _parse_rows(rows_list):
                found_local = {}
                for row in rows_list or []:
                    m_code = re.search(r">(\d{6})<", str(row.get("sys_key", "")))
                    code = m_code.group(1) if m_code else str(row.get("zqdm", "")).strip()
                    if code in target_codes:
                        raw_val = str(row.get("dqgm", "0")).replace(",", "").strip()
                        if raw_val and raw_val != "-":
                            val = float(raw_val) * (10000.0 if is_wan else 1.0)
                            if val > 0:
                                found_local[code] = (stat_date, val)
                return found_local

            result.update(_parse_rows(p1[0].get("data")))

            def _fetch_page(pg: int):
                resp = requests.get(
                    url,
                    params={"SHOWTYPE": "JSON", "CATALOGID": "1105", "TABKEY": "tab1", "PAGENO": pg, "PAGESIZE": 20},
                    headers=HEADERS_SZSE,
                    timeout=15,
                )
                resp.raise_for_status()
                js = resp.json()
                return _parse_rows(js[0].get("data") if js else [])

            if len(result) < len(target_codes):
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                    futs = [ex.submit(_fetch_page, pg) for pg in range(2, page_count + 1)]
                    for fut in concurrent.futures.as_completed(futs):
                        try:
                            for k, v in fut.result().items():
                                if k not in result:
                                    result[k] = v
                        except Exception:
                            pass
    except Exception as exc:
        print(f"[WARN] 深交所官网 JSON 直连失败，将尝试 AkShare 回退: {exc}")

    if len(result) == len(target_codes):
        return result

    # 回退：AkShare 深交所份额接口
    try:
        sz_df = ak.fund_etf_scale_szse()
        if not sz_df.empty and "基金代码" in sz_df.columns and "基金份额" in sz_df.columns:
            sub = sz_df[sz_df["基金代码"].astype(str).str.strip().isin(target_codes)]
            for _, row in sub.iterrows():
                code = str(row["基金代码"]).strip()
                if code not in result:
                    raw_val = pd.to_numeric(str(row["基金份额"]).replace(",", "").strip(), errors="coerce")
                    if pd.notna(raw_val) and raw_val > 0:
                        result[code] = ("LATEST", float(raw_val))
    except Exception as exc:
        print(f"[WARN] AkShare 深交所份额回退失败: {exc}")
    return result


def fetch_spot_fallback_shares(target_codes: set) -> Dict[str, float]:
    fallback: Dict[str, float] = {}
    try:
        spot_df = ak.fund_etf_spot_em()
        sub = spot_df[spot_df["代码"].isin(target_codes)]
        for _, r in sub.iterrows():
            code = str(r["代码"])
            price = pd.to_numeric(r.get("最新价"), errors="coerce")
            mkt_cap = pd.to_numeric(r.get("流通市值"), errors="coerce")
            if pd.notna(price) and price > 0 and pd.notna(mkt_cap) and mkt_cap > 0:
                fallback[code] = float(mkt_cap / price)
    except Exception as exc:
        print(f"[WARN] AkShare 实时快照回退源获取失败: {exc}")
    return fallback


def fetch_etf_price_and_nav(
    code: str, exchange: str = "", lookback_days: int = 60
) -> Tuple[pd.DataFrame, Dict[str, float]]:
    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=lookback_days)).strftime("%Y%m%d")
    start_iso = (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    prefix = exchange.lower() if exchange else ("sh" if code.startswith(("5", "6")) else "sz")
    hist_df = pd.DataFrame()
    try:
        sina_df = ak.fund_etf_hist_sina(symbol=f"{prefix}{code}")
        if not sina_df.empty:
            sina_df = sina_df.copy()
            sina_df["date"] = sina_df["date"].astype(str)
            sina_df = sina_df[sina_df["date"] >= start_iso]
            hist_df = sina_df.rename(
                columns={"date": "日期", "close": "收盘", "amount": "成交额"}
            )[["日期", "收盘", "成交额"]].reset_index(drop=True)
    except Exception as exc:
        print(f"[WARN] {code} 新浪日线行情抓取失败，尝试东方财富回退: {exc}")

    if hist_df.empty:
        try:
            hist_df = ak.fund_etf_hist_em(
                symbol=code, period="daily", start_date=start_dt, end_date=end_dt, adjust=""
            )
        except Exception as exc:
            print(f"[WARN] {code} 日线行情抓取失败: {exc}")

    nav_map: Dict[str, float] = {}
    try:
        nav_fn = getattr(ak, "fund_exchange_nav_hist_em", None) or getattr(ak, "fund_etf_fund_info_em")
        nav_df = nav_fn(fund=code, start_date=start_dt, end_date=end_dt)
        if not nav_df.empty and "净值日期" in nav_df.columns and "单位净值" in nav_df.columns:
            for _, nr in nav_df.iterrows():
                dt_str = str(nr["净值日期"])
                nv = pd.to_numeric(nr["单位净值"], errors="coerce")
                if pd.notna(nv) and nv > 0:
                    nav_map[dt_str] = float(nv)
    except Exception as exc:
        print(f"[WARN] {code} 净值抓取失败: {exc}")

    return hist_df, nav_map


def validate_share_unit(code: str, raw_shares: float, approx_shares: Optional[float]) -> float:
    if approx_shares is None or approx_shares <= 0 or raw_shares <= 0:
        return raw_shares
    ratio = raw_shares / approx_shares
    if 0.00005 < ratio < 0.0002:
        print(f"[INFO] {code} 检测到单位为万份，已自动乘以 10,000 统一为份。")
        return raw_shares * 10000.0
    if 5000 < ratio < 20000:
        print(f"[INFO] {code} 检测到重复换算，已自动除以 10,000 统一为份。")
        return raw_shares / 10000.0
    return raw_shares


def load_baseline(path: Path = BASELINE_PATH) -> pd.DataFrame:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    df = pd.DataFrame(raw["etfs"])
    df["national_team_base_shares"] = (
        df["huijin_investment_shares"]
        + df["huijin_amc_shares"]
        + df["huijin_sma_shares"]
        + df["other_national_team_shares"]
    )
    df["floor_with_feeder_shares"] = (
        df["national_team_base_shares"] + df["feeder_fund_shares"]
    )
    return df


def run_daily_pipeline() -> None:
    import concurrent.futures

    init_db()
    base_df = load_baseline()
    sh_codes = set(base_df[base_df["exchange"] == "SH"]["code"])
    sz_codes = set(base_df[base_df["exchange"] == "SZ"]["code"])

    # 读取数据库已有最新日期与近期非空字段，用于自动断档检测和无损保护
    conn = sqlite3.connect(DB_PATH)
    existing_df = pd.read_sql_query(
        "SELECT trade_date, code, total_shares, nav, share_source FROM etf_daily_metrics",
        conn,
    )
    conn.close()
    db_max_date = str(existing_df["trade_date"].max()) if not existing_df.empty else ""
    existing_map: Dict[Tuple[str, str], Dict] = {}
    sh_present_by_date: Dict[str, set] = {}
    for _, er in existing_df.iterrows():
        key = (str(er["trade_date"]), str(er["code"]))
        existing_map[key] = {
            "total_shares": float(er["total_shares"]) if pd.notna(er["total_shares"]) else np.nan,
            "nav": float(er["nav"]) if pd.notna(er["nav"]) else np.nan,
            "share_source": er["share_source"],
        }
        if er["code"] in sh_codes and pd.notna(er["total_shares"]):
            sh_present_by_date.setdefault(str(er["trade_date"]), set()).add(str(er["code"]))

    print("1/3 正在抓取上交所 / 深交所最新 ETF 总份额...")
    sse_shares = fetch_sse_etf_shares(sh_codes)
    szse_shares = fetch_szse_etf_shares(sz_codes)
    missing_codes = (sh_codes - set(sse_shares)) | (sz_codes - set(szse_shares))
    fallback_shares = fetch_spot_fallback_shares(missing_codes) if missing_codes else {}

    print("2/3 正在抓取行情、成交额与单位净值（含自动断档检测与回补）...")
    hist_by_code: Dict[str, pd.DataFrame] = {}
    nav_by_code: Dict[str, Dict[str, float]] = {}
    vol_metrics: Dict[str, float] = {}
    all_recent_dates = set()

    for _, row in base_df.iterrows():
        code = row["code"]
        exch = row["exchange"]
        hist_df, nav_map = fetch_etf_price_and_nav(code, exch, lookback_days=60)
        if hist_df.empty:
            continue
        hist_by_code[code] = hist_df
        nav_by_code[code] = nav_map
        all_recent_dates.update(hist_df["日期"].astype(str).tolist())

        latest_amt = float(hist_df.iloc[-1]["成交额"])
        if len(hist_df) >= 21:
            ma20_amount = hist_df.iloc[-21:-1]["成交额"].astype(float).mean()
        else:
            ma20_amount = hist_df["成交额"].astype(float).mean()
        vol_metrics[code] = latest_amt / ma20_amount if ma20_amount > 0 else np.nan
        time.sleep(0.08)

    if not all_recent_dates:
        print("[WARN] 未获取到任何日线行情，终止本次更新。")
        return

    sorted_recent = sorted(all_recent_dates)
    latest_trade_date = sorted_recent[-1]

    # 识别所有新增及断档交易日：
    # 1) 大于 db_max_date 的全部交易日（若隔了 N 天没跑，中间漏掉的交易日都在这里！）
    # 2) latest_trade_date 本身（支持同日重跑刷新）
    # 3) 近 10 个交易日内任何沪市份额有缺失的日期
    if db_max_date:
        new_and_gap_dates = [d for d in sorted_recent if d > db_max_date]
    else:
        new_and_gap_dates = [latest_trade_date]

    recent_sh_missing = [
        d for d in sorted_recent[-10:]
        if len(sh_present_by_date.get(d, set())) < len(sh_codes)
    ]
    target_dates = sorted(set(new_and_gap_dates) | {latest_trade_date} | set(recent_sh_missing))
    intermediate_gap_dates = [d for d in target_dates if d < latest_trade_date]

    if intermediate_gap_dates:
        print(
            f"[GAP] 检测到近期存在 {len(intermediate_gap_dates)} 个缺失/未补齐交易日 {intermediate_gap_dates}，"
            "正在自动回补全部 23 只行情/净值及沪市 15 只精确份额（深市缺失日份额不插值、防跨日失真）..."
        )

    # 构建按日期索引的上交所精确份额映射（最新日优先用已抓结果，缺失/历史日按 STAT_DATE 并发回查）
    sse_by_date: Dict[str, Dict[str, float]] = {}
    for code, (s_dt, s_val) in sse_shares.items():
        if s_dt:
            sse_by_date.setdefault(s_dt, {})[code] = s_val

    sse_dates_to_backfill = [
        d for d in target_dates
        if len(sse_by_date.get(d, {})) < len(sh_codes)
        and len(sh_present_by_date.get(d, set())) < len(sh_codes)
    ]
    if sse_dates_to_backfill:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(fetch_sse_etf_shares_for_date, d, sh_codes): d for d in sse_dates_to_backfill}
            for fut in concurrent.futures.as_completed(futs):
                d = futs[fut]
                try:
                    res = fut.result()
                    if res:
                        sse_by_date.setdefault(d, {}).update(res)
                        print(f"  [SSE 回补] {d}: 补齐 {len(res)}/{len(sh_codes)} 只沪市 ETF 精确份额")
                except Exception as exc:
                    print(f"  [WARN] SSE {d} 回补失败: {exc}")

    # 组装待写入记录（按日期精确对齐，不把旧份额错盖到新日期，也不把已有非空值覆盖成 NaN）
    records_to_save = []
    for _, row in base_df.iterrows():
        code = row["code"]
        exch = row["exchange"]
        hist_df = hist_by_code.get(code)
        if hist_df is None or hist_df.empty:
            continue
        bar_map = {str(r["日期"]): r for _, r in hist_df.iterrows()}
        nav_map = nav_by_code.get(code, {})

        for dt in target_dates:
            if dt not in bar_map:
                continue
            bar = bar_map[dt]
            close_price = float(bar["收盘"])
            amount_yuan = float(bar["成交额"])
            prev_rec = existing_map.get((dt, code), {})

            nav_val = nav_map.get(dt)
            if nav_val is None and pd.notna(prev_rec.get("nav", np.nan)):
                nav_val = float(prev_rec["nav"])

            raw_shares = np.nan
            share_source = "PRICE_ONLY_GAP" if dt < latest_trade_date else "MISSING"

            if exch == "SH":
                if dt in sse_by_date and code in sse_by_date[dt]:
                    raw_shares = sse_by_date[dt][code]
                    share_source = "EXCHANGE_DIRECT" if dt == latest_trade_date else "SSE_HIST_GAP_FILL"
                elif dt == latest_trade_date and code in fallback_shares:
                    raw_shares = fallback_shares[code]
                    share_source = "SPOT_FALLBACK"
                elif pd.notna(prev_rec.get("total_shares", np.nan)):
                    raw_shares = float(prev_rec["total_shares"])
                    share_source = prev_rec.get("share_source") or "EXCHANGE_DIRECT"
            else:
                # 深市仅在官方公布日期与交易日一致（或回退源标注 LATEST 且为最新交易日）时写入份额
                if code in szse_shares:
                    sz_dt, sz_val = szse_shares[code]
                    if sz_dt == dt or (sz_dt == "LATEST" and dt == latest_trade_date):
                        raw_shares = sz_val
                        share_source = "EXCHANGE_DIRECT"
                if pd.isna(raw_shares) and dt == latest_trade_date and code in fallback_shares:
                    raw_shares = fallback_shares[code]
                    share_source = "SPOT_FALLBACK"
                if pd.isna(raw_shares) and pd.notna(prev_rec.get("total_shares", np.nan)):
                    raw_shares = float(prev_rec["total_shares"])
                    share_source = prev_rec.get("share_source") or "EXCHANGE_DIRECT"

            if pd.notna(raw_shares):
                raw_shares = validate_share_unit(code, raw_shares, fallback_shares.get(code))

            nav_used = nav_val if (nav_val and nav_val > 0) else close_price
            premium_pct = (close_price - nav_used) / nav_used * 100.0 if nav_val else np.nan

            records_to_save.append(
                {
                    "trade_date": dt,
                    "code": code,
                    "name": row["name"],
                    "index_group": row["index_group"],
                    "close_price": close_price,
                    "nav": nav_val if nav_val is not None else np.nan,
                    "premium_rate_pct": premium_pct,
                    "amount_yuan": amount_yuan,
                    "total_shares": raw_shares,
                    "share_source": share_source,
                }
            )

    save_daily_records(pd.DataFrame(records_to_save))
    print(f"已写入/更新 {len(records_to_save)} 条记录（覆盖日期: {target_dates[0]} ~ {target_dates[-1]}）。")

    print("3/3 正在执行多维信号检测与报告输出...\n")
    generate_report(base_df, vol_metrics)


def generate_report(base_df: pd.DataFrame, vol_metrics: Dict[str, float]) -> None:
    conn = sqlite3.connect(DB_PATH)
    hist_db = pd.read_sql_query(
        "SELECT * FROM etf_daily_metrics ORDER BY code, trade_date ASC", conn
    )
    conn.close()

    if hist_db.empty:
        print("暂无历史数据可分析。")
        return

    # 全市场交易日历映射，严格保证仅对“相邻两个连续交易日”做份额差值，防跨日失真
    all_market_dates = sorted(hist_db["trade_date"].unique().tolist())
    prev_market_date = {
        all_market_dates[i]: all_market_dates[i - 1] for i in range(1, len(all_market_dates))
    }

    report_rows = []
    for _, base in base_df.iterrows():
        code = base["code"]
        sub = hist_db[hist_db["code"] == code].copy().reset_index(drop=True)
        if sub.empty:
            continue

        latest = sub.iloc[-1]
        cur_date = str(latest["trade_date"])
        cur_shares = latest["total_shares"]
        nav_or_close = latest["nav"] if pd.notna(latest["nav"]) else latest["close_price"]

        expected_prev = prev_market_date.get(cur_date)
        if (
            len(sub) >= 2
            and expected_prev is not None
            and str(sub.iloc[-2]["trade_date"]) == expected_prev
            and pd.notna(cur_shares)
            and pd.notna(sub.iloc[-2]["total_shares"])
        ):
            prev_shares = sub.iloc[-2]["total_shares"]
            delta_shares = cur_shares - prev_shares
            est_flow_yi = (delta_shares * nav_or_close) / 1e8
        else:
            delta_shares = np.nan
            est_flow_yi = np.nan

        # 仅在相邻连续交易日上计算历史日变化分布（Z 值）
        sub["prev_dt"] = sub["trade_date"].shift(1)
        sub["is_adj"] = sub["trade_date"].map(prev_market_date) == sub["prev_dt"]
        sub["delta_shares"] = np.where(
            sub["is_adj"] & sub["total_shares"].notna() & sub["total_shares"].shift(1).notna(),
            sub["total_shares"] - sub["total_shares"].shift(1),
            np.nan,
        )
        valid_deltas = sub["delta_shares"].dropna()
        if len(valid_deltas) >= 10 and pd.notna(delta_shares):
            mean_d = valid_deltas.iloc[-20:].mean()
            std_d = valid_deltas.iloc[-20:].std()
            flow_zscore = (delta_shares - mean_d) / std_d if std_d and std_d > 0 else np.nan
        else:
            flow_zscore = np.nan

        signals: List[str] = []
        nt_base = base["national_team_base_shares"]
        floor_feeder = base["floor_with_feeder_shares"]
        vol_ratio = vol_metrics.get(code, np.nan)
        prem = latest["premium_rate_pct"]

        if nt_base > 0 and pd.notna(cur_shares):
            if cur_shares < nt_base:
                min_cut_yi = ((nt_base - cur_shares) * nav_or_close) / 1e8
                signals.append(f"🔴硬倒挂(至少已减持{min_cut_yi:.1f}亿)")
            elif floor_feeder > nt_base and cur_shares < floor_feeder:
                signals.append("🟠扣联接倒挂(大概率已减持)")

            est_ratio_pct = (nt_base / cur_shares) * 100.0
            if 18.0 <= est_ratio_pct <= 22.0:
                signals.append(f"⚠️临近20%披露线({est_ratio_pct:.1f}%)")
        elif base["below_20pct_blindspot"] and pd.notna(cur_shares):
            upper_cap_yi = (cur_shares * 0.20 * nav_or_close) / 1e8
            signals.append(f"ℹ️季报盲区(20%上限≈{upper_cap_yi:.0f}亿)")

        if pd.notna(vol_ratio) and vol_ratio >= 2.5:
            if pd.notna(est_flow_yi) and est_flow_yi >= 10.0:
                signals.append("🟢放量巨额净申购(疑似护盘)")
            elif pd.notna(est_flow_yi) and est_flow_yi <= -10.0:
                signals.append("🔵放量巨额净赎回(疑似降温)")
            elif pd.notna(est_flow_yi) and abs(est_flow_yi) < 3.0 and vol_ratio >= 3.0:
                signals.append("🟡爆量无份额变化(警惕二级存量换手)")

        report_rows.append(
            {
                "日期": latest["trade_date"],
                "指数": base["index_group"],
                "代码": code,
                "名称": base["name"],
                "总份额(亿份)": round(cur_shares / 1e8, 2) if pd.notna(cur_shares) else np.nan,
                "日净流(亿)": round(est_flow_yi, 2) if pd.notna(est_flow_yi) else np.nan,
                "成交额(亿)": round(latest["amount_yuan"] / 1e8, 2),
                "20日量比": round(vol_ratio, 2) if pd.notna(vol_ratio) else np.nan,
                "折溢价(%)": round(prem, 3) if pd.notna(prem) else np.nan,
                "Z值": round(flow_zscore, 2) if pd.notna(flow_zscore) else np.nan,
                "预警信号": " | ".join(signals) if signals else "-",
            }
        )

    res_df = pd.DataFrame(report_rows)
    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 160)
    print("=== 单只核心宽基 ETF 监控明细 ===")
    print(res_df.to_string(index=False))

    print("\n=== 按跟踪指数合并汇总（防跨产品调仓盲区） ===")
    group_df = (
        res_df.groupby("指数", as_index=False)
        .agg(
            总份额_亿份=("总份额(亿份)", "sum"),
            日净流合计_亿=("日净流(亿)", "sum"),
            成交额合计_亿=("成交额(亿)", "sum"),
            平均20日量比=("20日量比", "mean"),
        )
        .round(2)
    )
    print(group_df.to_string(index=False))

    from notifier import dispatch_notifications
    dispatch_notifications(res_df, group_df)


if __name__ == "__main__":
    run_daily_pipeline()
