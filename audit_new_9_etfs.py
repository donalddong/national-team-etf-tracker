import json
import re
import time
from pathlib import Path

import akshare as ak
import pandas as pd
import pdfplumber
import requests
from bs4 import BeautifulSoup

from cross_validate_holdings import clean, classify, extract_2025_annual_info, parse_num

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}

NEW_ETFS = [
    ("510100", "SH", "易方达上证50ETF", "上证50"),
    ("512500", "SH", "华夏中证500ETF", "中证500"),
    ("159922", "SZ", "嘉实中证500ETF", "中证500"),
    ("159952", "SZ", "广发创业板ETF", "创业板"),
    ("159977", "SZ", "天弘创业板ETF", "创业板"),
    ("588050", "SH", "工银科创50ETF", "科创50"),
    ("510230", "SH", "国泰上证180金融ETF", "上证180金融"),
    ("515800", "SH", "汇添富中证800ETF", "中证800"),
    ("560050", "SH", "汇添富MSCI中国A50ETF", "MSCI A50"),
]


def fetch_f10_cyrjg(code: str):
    url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=cyrjg&code={code}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        m = re.search(r'content:"(.*?)"', r.text, re.S)
        if not m:
            return {}
        soup = BeautifulSoup(m.group(1).replace('\\"', '"'), "lxml")
        out = {}
        for tr in soup.select("tr")[1:]:
            tds = [td.get_text(strip=True) for td in tr.select("td")]
            if len(tds) >= 5 and tds[0] in ("2026-06-30", "2025-12-31", "2025-06-30"):
                out[tds[0]] = {
                    "inst_pct": tds[1],
                    "indiv_pct": tds[2],
                    "tot_yi": tds[4],
                }
        return out
    except Exception as exc:
        return {"err": str(exc)}


def extract_period_summary(pdf_path: Path):
    end_shares = None
    inst_pct = None
    over20_rows = []
    feeder_shares = None
    with pdfplumber.open(pdf_path) as pdf:
        n = len(pdf.pages)
        start_i = max(0, n - 25) if n > 25 else 0
        for i in range(start_i, n):
            txt = pdf.pages[i].extract_text() or ""
            if end_shares is None:
                m = re.search(r"(?:本报告期期末基金份额总额|报告期期末基金份额总额)[^\d]*([\d,]+\.\d+)", txt)
                if m:
                    end_shares = int(round(parse_num(m.group(1))))
            if "机构投资者" in txt and "个人投资者" in txt and inst_pct is None:
                for tbl in pdf.pages[i].extract_tables() or []:
                    for row in tbl:
                        rtxt = "".join(clean(c) for c in row)
                        if "合计" in rtxt or "场内" in rtxt or "机构" in rtxt:
                            pass
                # Regex fallback for institutional % in holder structure table
                m2 = re.search(r"持有份额\s*占总份额比例[^\n]*\n[^\n]*?(\d+\.\d+)%", txt)
                if m2:
                    inst_pct = float(m2.group(1))
            if ("达到或超过" in txt or "达到或者超过" in txt) and "20%" in txt:
                if "无单一投资者" in clean(txt) or "不存在单一投资者" in clean(txt) or "不适用" in clean(txt):
                    over20_rows.append("无")
                else:
                    for tbl in pdf.pages[i].extract_tables() or []:
                        if not tbl:
                            continue
                        flat = "".join(clean(c) for row in tbl[:3] for c in row)
                        if "期初" in flat and "持有份额" in flat:
                            for row in tbl[1:]:
                                c_row = [clean(c) for c in row if clean(c)]
                                if any(re.search(r"\d+\.\d+", x) for x in c_row):
                                    over20_rows.append(" | ".join(c_row))
            if "联接" in txt and feeder_shares is None:
                m3 = re.search(r"联接[^\d\n]{0,30}([\d,]+\.\d{2})\s+(\d+\.\d{2})%", txt)
                if m3:
                    feeder_shares = int(round(parse_num(m3.group(1))))
    return {
        "end_shares": end_shares,
        "inst_pct": inst_pct,
        "over20": over20_rows,
        "feeder_hint": feeder_shares,
    }


def main():
    dirs = {
        "2025_annual": Path("reports/2025_annual"),
        "2026_mid": Path("reports/2026_mid"),
        "2026_q3": Path("reports/2026_q3"),
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    results = []
    for code, ex, name, grp in NEW_ETFS:
        print(f"\n================ {code} {name} ({ex} / {grp}) ================")
        r = requests.get(
            "https://api.fund.eastmoney.com/f10/JJGG",
            params={"fundcode": code, "pageIndex": 1, "pageSize": 35, "type": 3},
            headers=HEADERS,
            timeout=15,
        )
        items = r.json().get("Data") or []
        picked = {"2025_annual": None, "2026_mid": None, "2026_q3": None}
        for it in items:
            t = it.get("TITLE", "")
            if any(k in t for k in ["2025年年度报告", "二〇二五年年度报告", "二0二五年年度报告"]) and "摘要" not in t and "提示" not in t and picked["2025_annual"] is None:
                picked["2025_annual"] = it
            if any(k in t for k in ["2026年中期报告", "二〇二六年中期报告", "二0二六年中期报告"]) and "摘要" not in t and "提示" not in t and picked["2026_mid"] is None:
                picked["2026_mid"] = it
            if any(k in t for k in ["2026年第3季度报告", "2026年第三季度报告", "二〇二六年第3季度报告", "二〇二六年第三季度报告"]) and "提示" not in t and picked["2026_q3"] is None:
                picked["2026_q3"] = it

        paths = {}
        for kind, it in picked.items():
            if not it:
                print(f"  [MISS] {kind}")
                continue
            ann_id = it["ID"]
            short_tag = "annual" if kind == "2025_annual" else ("mid" if kind == "2026_mid" else "q3")
            out_path = dirs[kind] / f"{code}_{short_tag}_{ann_id}.pdf"
            if not out_path.exists() or out_path.stat().st_size < 10000:
                resp = requests.get(f"https://pdf.dfcfw.com/pdf/H2_{ann_id}_1.pdf", headers=HEADERS, timeout=30)
                resp.raise_for_status()
                out_path.write_bytes(resp.content)
            paths[kind] = out_path
            print(f"  [PDF] {kind}: {out_path.name} ({out_path.stat().st_size:,} B)")

        # Parse 2025 annual
        ann25 = extract_2025_annual_info(paths["2025_annual"]) if "2025_annual" in paths else {}
        mid26 = extract_period_summary(paths["2026_mid"]) if "2026_mid" in paths else {}
        q326 = extract_period_summary(paths["2026_q3"]) if "2026_q3" in paths else {}
        f10 = fetch_f10_cyrjg(code)

        # Fetch exact 2025-12-31 NAV
        nav25 = None
        try:
            ndf = ak.fund_exchange_nav_hist_em(fund=code, start_date="20251225", end_date="20260105")
            if not ndf.empty:
                m = ndf[ndf["净值日期"].astype(str) == "2025-12-31"]
                if not m.empty:
                    nav25 = float(m.iloc[0]["单位净值"])
        except Exception as exc:
            print(f"  [WARN] nav25 err: {exc}")

        print(f"  2025-12-31 NAV={nav25} | 25期末总份额={ann25.get('total_end_shares')} | 26H1={mid26.get('end_shares')} | 26Q3={q326.get('end_shares')}")
        print(f"  F10 cyrjg: {f10}")
        print("  2025年报前十名持有人:")
        for h in ann25.get("top10", []):
            print(f"    [{h['bucket'] or '-':<24}] {h['name']} | {h['shares']:,} 份 | {h['pct']}%")
        if ann25.get("over20"):
            print("  2025年报>=20%表:", ann25["over20"][:4])
        print("  2026H1 >=20%:", mid26.get("over20"))
        print("  2026Q3 >=20%:", q326.get("over20"))

        results.append({
            "code": code, "exchange": ex, "name": name, "index_group": grp,
            "nav_2025": nav25, "ann25": ann25, "mid26": mid26, "q326": q326, "f10": f10,
        })
        time.sleep(0.15)

    Path("reports/new_9_etfs_audit.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\nSaved reports/new_9_etfs_audit.json")


if __name__ == "__main__":
    main()
