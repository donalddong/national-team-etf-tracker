import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber
import requests
from bs4 import BeautifulSoup


ENTITY_RULES = [
    ("huijin_sma_shares", [r"汇金资管单一资产管理计划", r"中央汇金.*单一资产管理计划", r"易方达基金.*中央汇金.*单一", r"华夏基金.*中央汇金.*单一", r"嘉实基金.*中央汇金.*单一", r"广发基金.*中央汇金.*单一", r"富国基金.*中央汇金.*单一", r"南方基金.*中央汇金.*单一"]),
    ("huijin_investment_shares", [r"中央汇金投资有限责任公司"]),
    ("huijin_amc_shares", [r"中央汇金资产管理有限责任公司"]),
    (
        "other_national_team_shares",
        [
            r"国新投资有限公司",
            r"诚通金控投资有限公司",
            r"中国诚通控股",
            r"中国证券金融股份有限公司",
            r"全国社会保障基金",
            r"中国国新",
            r"国风投",
        ],
    ),
    ("feeder_fund_shares", [r"联接基金", r"发起式联接"]),
]


def clean(s: Optional[str]) -> str:
    return re.sub(r"\s+", "", str(s or "")).strip()


def parse_num(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    c = clean(s).replace(",", "").replace("，", "")
    m = re.search(r"(\d+(?:\.\d+)?)", c)
    return float(m.group(1)) if m else None


def classify(name: str) -> Optional[str]:
    c = clean(name)
    for field, pats in ENTITY_RULES:
        for p in pats:
            if re.search(p, c):
                return field
    return None


def extract_2025_annual_info(pdf_path: Path) -> Dict:
    """Extract top-10 holders, total ending shares, inst ratio, and >=20% table from last ~22 pages."""
    top10: List[Dict] = []
    over20: List[Dict] = []
    total_end_shares: Optional[float] = None
    inst_shares: Optional[float] = None
    inst_pct: Optional[float] = None
    feeder_struct_shares: Optional[float] = None
    raw_top10_pages: List[int] = []

    with pdfplumber.open(pdf_path) as pdf:
        n = len(pdf.pages)
        start_idx = max(0, n - 25)
        in_top10 = False

        for i in range(start_idx, n):
            page = pdf.pages[i]
            txt = page.extract_text() or ""

            # Total ending shares
            if "本报告期期末基金份额总额" in txt and total_end_shares is None:
                m = re.search(r"本报告期期末基金份额总额[^\d]*([\d,]+\.\d+)", txt)
                if m:
                    total_end_shares = parse_num(m.group(1))

            # Detect Top-10 holders section (can span 2 pages)
            if "前十名持有人" in txt or "前十名场内基金份额持有人" in txt:
                in_top10 = True
            if in_top10:
                raw_top10_pages.append(i + 1)
                for tbl in page.extract_tables() or []:
                    if not tbl:
                        continue
                    # Merge header check across first 2 rows
                    hdr_rows = min(2, len(tbl))
                    hdr_text = "".join(clean(c) for row in tbl[:hdr_rows] for c in row)
                    # Find name and share columns
                    name_col, share_col, pct_col = None, None, None
                    data_start = 0
                    if "持有人名称" in hdr_text or ("持有人" in hdr_text and "持有份额" in hdr_text):
                        for r_i in range(hdr_rows):
                            for c_i, cell in enumerate(tbl[r_i]):
                                ct = clean(cell)
                                if "持有人名称" in ct:
                                    name_col = c_i
                                elif "持有份额" in ct and "比例" not in ct and "占" not in ct:
                                    share_col = c_i
                                elif "比例" in ct or "%" in ct:
                                    pct_col = c_i
                            if name_col is not None and share_col is not None:
                                data_start = r_i + 1
                                break
                    elif top10 and len(tbl[0]) >= 3:
                        # Continuation table on next page
                        # Guess cols: [seq, name, shares, pct] or [name, shares, pct]
                        first_row = [clean(c) for c in tbl[0]]
                        if len(first_row) >= 4 and re.fullmatch(r"\d+", first_row[0]):
                            name_col, share_col, pct_col = 1, 2, 3
                        elif len(first_row) >= 3 and re.search(r"[\u4e00-\u9fff]", first_row[0]):
                            name_col, share_col, pct_col = 0, 1, 2

                    if name_col is not None and share_col is not None:
                        for row in tbl[data_start:]:
                            if len(row) <= max(name_col, share_col):
                                continue
                            hname = clean(row[name_col])
                            hshare = parse_num(row[share_col])
                            hpct = parse_num(row[pct_col]) if (pct_col is not None and len(row) > pct_col) else None
                            if hname and hshare and hshare > 100000 and "合计" not in hname and "持有人名称" not in hname:
                                top10.append({
                                    "name": hname,
                                    "shares": int(round(hshare)),
                                    "pct": hpct,
                                    "bucket": classify(hname),
                                })

                if any(stop in txt for stop in ["从业人员持有本基金", "开放式基金份额变动", "§10"]):
                    in_top10 = False

            # Detect >=20% section
            if ("达到或超过" in txt or "达到或者超过" in txt) and "20%" in txt and "期初" in txt:
                for tbl in page.extract_tables() or []:
                    if not tbl or len(tbl) < 2:
                        continue
                    flat = "".join(clean(c) for row in tbl[:3] for c in row)
                    if "期初" in flat and "持有份额" in flat:
                        # Find numeric rows
                        for row in tbl[1:]:
                            nums = [parse_num(c) for c in row if parse_num(c) is not None and parse_num(c) > 1_000_000]
                            pcts = [clean(c) for c in row if re.search(r"\d+\.\d+%?", clean(c))]
                            if len(nums) >= 2:
                                over20.append({
                                    "row": [clean(c) for c in row],
                                    "big_nums": [int(round(x)) for x in nums],
                                })

    return {
        "total_end_shares": int(round(total_end_shares)) if total_end_shares else None,
        "top10_pages": raw_top10_pages,
        "top10": top10,
        "over20": over20,
    }


def extract_2026_period_info(pdf_path: Path) -> Dict:
    """Extract ending shares, >=20% presence & text, and inst ratio from 2026 mid/q3."""
    end_shares = None
    begin_shares = None
    has_over20 = False
    over20_snippet = ""
    over20_rows = []
    with pdfplumber.open(pdf_path) as pdf:
        n = len(pdf.pages)
        start_idx = max(0, n - 15)
        for i in range(start_idx, n):
            txt = pdf.pages[i].extract_text() or ""
            if end_shares is None:
                m = re.search(r"(?:本报告期|报告期)期末基金份额总额[^\d]*([\d,]+\.\d+)", txt)
                if m:
                    end_shares = int(round(parse_num(m.group(1))))
            if begin_shares is None:
                m = re.search(r"(?:本报告期|报告期)期初基金份额总额[^\d]*([\d,]+\.\d+)", txt)
                if m:
                    begin_shares = int(round(parse_num(m.group(1))))
            if ("单一投资者" in txt and "20%" in txt) and ("无需要披露" not in txt and "未有单一投资者" not in txt and "不存在达到或超过" not in txt):
                if "期初" in txt or "持有份额" in txt:
                    has_over20 = True
                    idx = txt.find("单一投资者")
                    over20_snippet = txt[max(0, idx - 10):idx + 600].replace("\n", " ")
                    for tbl in pdf.pages[i].extract_tables() or []:
                        flat = "".join(clean(c) for row in tbl[:3] for c in row)
                        if "期初" in flat or "持有份额" in flat:
                            for row in tbl[1:]:
                                r_clean = [clean(c) for c in row if clean(c)]
                                if r_clean:
                                    over20_rows.append(r_clean)
    return {
        "begin_shares": begin_shares,
        "end_shares": end_shares,
        "has_over20": has_over20,
        "over20_snippet": over20_snippet[:350],
        "over20_rows": over20_rows[:8],
    }


def fetch_eastmoney_cyrjg(code: str) -> Dict[str, Dict]:
    """Independent source: Eastmoney Fund F10 cyrjg holder structure."""
    url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=cyrjg&code={code}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://fundf10.eastmoney.com/"}, timeout=15)
    soup = BeautifulSoup(r.text, "lxml")
    out = {}
    for tr in soup.select("tbody tr"):
        tds = [clean(td.get_text()) for td in tr.select("td")]
        if len(tds) >= 5:
            dt = tds[0]
            if dt in {"2025-12-31", "2026-06-30"}:
                out[dt] = {
                    "inst_pct": parse_num(tds[1]),
                    "indiv_pct": parse_num(tds[2]),
                    "internal_pct": parse_num(tds[3]),
                    "total_shares_yi": parse_num(tds[4]),
                }
    return out


def main() -> None:
    manifest = json.loads(Path("reports/manifest.json").read_text(encoding="utf-8"))
    results = []
    for item in manifest:
        code = item["code"]
        name = item["name"]
        print(f"\n================ {code} {name} ================")
        ann = extract_2025_annual_info(Path(item["2025_annual"]["file"]))
        mid = extract_2026_period_info(Path(item["2026_mid"]["file"]))
        q3 = extract_2026_period_info(Path(item["2026_q3"]["file"]))
        f10 = fetch_eastmoney_cyrjg(code)

        print(f"  2025-12-31 PDF total: {ann['total_end_shares']} | F10: {f10.get('2025-12-31')}")
        print(f"  2026-06-30 PDF total: {mid['end_shares']} | F10: {f10.get('2026-06-30')} | >=20%: {mid['has_over20']}")
        print(f"  2026-09-30 PDF total: {q3['end_shares']} | >=20%: {q3['has_over20']}")
        print(f"  2025 Top10 rows extracted ({len(ann['top10'])}):")
        for r in ann["top10"]:
            tag = f"  <-- [{r['bucket']}]" if r["bucket"] else ""
            print(f"    {r['name'][:42]:<42} | {r['shares']:>15,} | {r['pct']}%{tag}")
        if ann["over20"]:
            print(f"  2025 >=20% table: {ann['over20']}")
        if mid["has_over20"]:
            print(f"  2026H1 >=20% rows: {mid['over20_rows']}")
        if q3["has_over20"]:
            print(f"  2026Q3 >=20% rows: {q3['over20_rows']}")

        results.append({
            "code": code,
            "name": name,
            "ann_2025": ann,
            "mid_2026": mid,
            "q3_2026": q3,
            "f10_cyrjg": f10,
        })

    Path("reports/cross_validation_raw.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\nSaved reports/cross_validation_raw.json")


if __name__ == "__main__":
    main()
