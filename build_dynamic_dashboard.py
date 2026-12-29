import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd


def build_payload() -> dict:
    base_raw = json.loads(Path("baseline_holdings.json").read_text(encoding="utf-8"))
    base_map = {e["code"]: e for e in base_raw["etfs"]}

    audit_map = {}
    audit_path = Path("reports/cross_validation_audit.json")
    if audit_path.exists():
        for r in json.loads(audit_path.read_text(encoding="utf-8")):
            audit_map[r["code"]] = r

    conn = sqlite3.connect("etf_tracker.db")
    df = pd.read_sql_query(
        "SELECT * FROM etf_daily_metrics ORDER BY code, trade_date ASC", conn
    )
    conn.close()

    df["nav_used"] = df["nav"].fillna(df["close_price"])
    df = df.sort_values(["code", "trade_date"]).copy()

    dates = sorted(df["trade_date"].unique().tolist())
    prev_market_date = {dates[i]: dates[i - 1] for i in range(1, len(dates))}

    # Compute daily metrics per ETF (STRICTLY only diff two adjacent market trading days where BOTH have shares!)
    def _enrich(g: pd.DataFrame) -> pd.DataFrame:
        g = g.sort_values("trade_date").copy()
        prev_sh = g["total_shares"].shift(1)
        prev_dt = g["trade_date"].shift(1)
        is_adjacent = g["trade_date"].map(prev_market_date) == prev_dt
        g["delta_shares"] = np.where(
            is_adjacent & g["total_shares"].notna() & prev_sh.notna(),
            g["total_shares"] - prev_sh,
            np.nan,
        )
        g["net_flow_yi"] = (g["delta_shares"] * g["nav_used"]) / 1e8
        g["ma20_amt"] = g["amount_yuan"].shift(1).rolling(20, min_periods=5).mean()
        g["vol_ratio_20d"] = g["amount_yuan"] / g["ma20_amt"]
        g["amt_yi"] = g["amount_yuan"] / 1e8
        g["shares_yi"] = g["total_shares"] / 1e8
        g["aum_yi"] = (g["total_shares"] * g["nav_used"]) / 1e8
        return g

    parts = []
    for code, g in df.groupby("code", sort=False):
        parts.append(_enrich(g))
    full = pd.concat(parts, ignore_index=True)

    # Daily series per ETF (compact format for frontend)
    series_by_code = {}
    alerts = []
    for code, g in full.groupby("code", sort=False):
        b = base_map[code]
        pts = []
        for _, r in g.iterrows():
            vr = round(float(r["vol_ratio_20d"]), 2) if pd.notna(r["vol_ratio_20d"]) else None
            nf = round(float(r["net_flow_yi"]), 2) if pd.notna(r["net_flow_yi"]) else None
            sh = round(float(r["shares_yi"]), 2) if pd.notna(r["shares_yi"]) else None
            am = round(float(r["amt_yi"]), 2) if pd.notna(r["amt_yi"]) else None
            pr = round(float(r["premium_rate_pct"]), 3) if pd.notna(r["premium_rate_pct"]) else None
            nv = round(float(r["nav_used"]), 4) if pd.notna(r["nav_used"]) else None
            pts.append({"d": r["trade_date"], "sh": sh, "nf": nf, "am": am, "vr": vr, "pr": pr, "nv": nv})

            # Detect daily cross-verified signals
            if vr is not None and vr >= 2.5:
                if nf is not None and nf >= 10.0:
                    alerts.append({
                        "date": r["trade_date"], "code": code, "name": b["name"],
                        "group": b["index_group"], "type": "护盘净申购", "level": "buy",
                        "nf": nf, "am": am, "vr": vr, "pr": pr,
                    })
                elif nf is not None and nf <= -10.0:
                    alerts.append({
                        "date": r["trade_date"], "code": code, "name": b["name"],
                        "group": b["index_group"], "type": "降温净赎回", "level": "sell",
                        "nf": nf, "am": am, "vr": vr, "pr": pr,
                    })
                elif nf is not None and abs(nf) < 3.0 and vr >= 3.0:
                    alerts.append({
                        "date": r["trade_date"], "code": code, "name": b["name"],
                        "group": b["index_group"], "type": "爆量无份额变化(存量换手)", "level": "churn",
                        "nf": nf, "am": am, "vr": vr, "pr": pr,
                    })
                elif nf is None and vr >= 3.0:
                    alerts.append({
                        "date": r["trade_date"], "code": code, "name": b["name"],
                        "group": b["index_group"], "type": "放量异动(深市待日更份额)", "level": "vol",
                        "nf": None, "am": am, "vr": vr, "pr": pr,
                    })
        series_by_code[code] = pts

    alerts.sort(key=lambda x: (x["date"], abs(x["nf"] or 0), x["vr"] or 0), reverse=True)

    # ETF metadata summary
    etfs_meta = []
    for e in base_raw["etfs"]:
        code = e["code"]
        a = audit_map.get(code, {})
        g = full[full["code"] == code]
        latest = g.iloc[-1]
        sh_valid = g[g["total_shares"].notna()]
        latest_sh = float(sh_valid.iloc[-1]["shares_yi"]) if not sh_valid.empty else None
        latest_nf = float(g.iloc[-1]["net_flow_yi"]) if pd.notna(g.iloc[-1]["net_flow_yi"]) else None
        latest_vr = float(g.iloc[-1]["vol_ratio_20d"]) if pd.notna(g.iloc[-1]["vol_ratio_20d"]) else None
        etfs_meta.append({
            "code": code,
            "exchange": e["exchange"],
            "name": e["name"],
            "group": e["index_group"],
            "has_daily_shares": e["exchange"] == "SH",
            "nt_2025_yi": a.get("nt_2025_yi", 0.0),
            "nt_2025_val_yi": a.get("nt_2025_val_yi", 0.0),
            "nt_pct_2025": a.get("nt_pct_2025", 0.0),
            "max_nt_2026h1_yi": a.get("max_nt_2026h1_yi", 0.0),
            "min_cut_h1_pct": a.get("min_cut_h1_pct", 0.0),
            "feeder_yi": round(e["feeder_fund_shares"] / 1e8, 2),
            "nav_2025": a.get("nav_2025", None),
            "nav": round(float(latest["nav_used"]), 4),
            "total_live_yi": round(latest_sh, 2) if latest_sh is not None else 0.0,
            "aum_live_yi": round(latest_sh * float(latest["nav_used"]), 1) if latest_sh is not None else 0.0,
            "latest_nf_yi": round(latest_nf, 2) if latest_nf is not None else None,
            "latest_vr": round(latest_vr, 2) if latest_vr is not None else None,
            "q4_inflow_yuan_yi": a.get("q4_inflow_yuan_yi", 0.0),
            "q4_inflow_shares_yi": a.get("q4_inflow_shares_yi", 0.0),
            "total_2026h1_yi": a.get("total_2026h1_yi", 0.0),
            "total_2026q3_yi": a.get("total_2026q3_yi", 0.0),
            "q3_over20": a.get("q3_over20", "-"),
            "audit": a.get("audit", "-"),
        })

    payload = {
        "updated_at": pd.Timestamp.now(tz="Asia/Shanghai").strftime("%Y-%m-%d %H:%M BJT"),
        "date_min": dates[0],
        "date_max": dates[-1],
        "dates": dates,
        "etfs": etfs_meta,
        "series": series_by_code,
        "alerts": alerts,
    }
    Path("reports").mkdir(parents=True, exist_ok=True)
    Path("reports/dashboard_payload.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    # Also write compact columnar JSON for the dynamic HTML dashboard
    # (1-decimal precision, sparse dict for mostly-null SZSE arrays, vr computed client-side from am)
    def _r1(v):
        if v is None:
            return None
        x = round(float(v), 1)
        if x == 0:
            return 0
        return int(x) if x == int(x) else x

    idx_map = {d: i for i, d in enumerate(dates)}
    compact_series = {}
    for code, pts in series_by_code.items():
        n = len(dates)
        sh, nf, am = [None] * n, [None] * n, [None] * n
        for pt in pts:
            i = idx_map[pt["d"]]
            sh[i], nf[i], am[i] = _r1(pt["sh"]), _r1(pt["nf"]), _r1(pt["am"])
        if sum(v is None for v in sh) > n // 2:
            sh = {str(i): v for i, v in enumerate(sh) if v is not None}
        if sum(v is None for v in nf) > n // 2:
            nf = {str(i): v for i, v in enumerate(nf) if v is not None}
        compact_series[code] = {"sh": sh, "nf": nf, "am": am}

    compact_payload = {**payload, "series": compact_series}
    compact_json = json.dumps(compact_payload, ensure_ascii=False, separators=(",", ":"))
    Path("reports/dashboard_compact.json").write_text(compact_json, encoding="utf-8")

    # Auto-refresh portable repo HTML (GitHub Pages / Codespaces) & local artifact HTML if present
    html_targets = [
        Path("docs/index.html"),
        Path("/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/1f0faf0f-a964-45c8-870b-a90eb3cacde2/etf_dashboard.html"),
    ]
    start_marker = "/*__ETF_PAYLOAD_START__*/"
    end_marker = "/*__ETF_PAYLOAD_END__*/"
    for html_path in html_targets:
        if html_path.exists():
            html_txt = html_path.read_text(encoding="utf-8")
            s_idx = html_txt.find(start_marker)
            e_idx = html_txt.find(end_marker)
            if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
                new_html = (
                    html_txt[: s_idx + len(start_marker)]
                    + compact_json
                    + html_txt[e_idx:]
                )
                html_path.write_text(new_html, encoding="utf-8")
                print(f"Auto-refreshed HTML dashboard payload: {html_path} ({len(new_html):,} bytes)")

    # Print summary of top daily flow events!
    print(f"Payload built: {len(dates)} trading days ({dates[0]} ~ {dates[-1]}), {len(alerts)} signal events, compact={len(compact_json):,} bytes.")
    daily_tot = full.groupby("trade_date", as_index=False).agg(
        sh_net_flow_yi=("net_flow_yi", "sum"),
        total_amt_yi=("amt_yi", "sum"),
    )
    print(f"\n=== 全区间 ({dates[0]} ~ {dates[-1]}) 23只汇金持仓ETF单日净申购 Top 10 交易日 ===")
    print(daily_tot.sort_values("sh_net_flow_yi", ascending=False).head(10).round(1).to_string(index=False))
    print(f"\n=== 全区间 ({dates[0]} ~ {dates[-1]}) 23只汇金持仓ETF单日净赎回 Top 10 交易日 ===")
    print(daily_tot.sort_values("sh_net_flow_yi", ascending=True).head(10).round(1).to_string(index=False))
    print(f"\n=== 放量交叉验证异动信号 ({len(alerts)} 条，展示最近 15 条) ===")
    for al in alerts[:15]:
        print(f"  {al['date']} | {al['code']} {al['name']:<14} | {al['type']:<14} | 净流 {str(al['nf']):>7}亿 | 成交 {al['am']:>6}亿 | 量比 {al['vr']}x")
    return payload


if __name__ == "__main__":
    build_payload()
