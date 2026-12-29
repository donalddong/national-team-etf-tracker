import argparse
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber
from bs4 import BeautifulSoup


BASELINE_PATH = Path("baseline_holdings.json")

ENTITY_RULES = [
    ("huijin_sma_shares", [r"汇金资管单一资产管理计划", r"中央汇金.*单一资产管理计划"]),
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
        ],
    ),
    ("feeder_fund_shares", [r"联接基金", r"发起式联接"]),
]


def clean_text(text: Optional[str]) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", "", str(text)).strip()


def parse_share_int(val: Optional[str]) -> Optional[int]:
    if not val:
        return None
    s = re.sub(r"[,\s，]", "", str(val))
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    return int(round(float(m.group(1))))


def classify_holder(holder_name: str) -> Optional[str]:
    cleaned = clean_text(holder_name)
    for field_name, patterns in ENTITY_RULES:
        for pat in patterns:
            if re.search(pat, cleaned):
                return field_name
    return None


def detect_fund_code(file_path: Path, sample_text: str, known_codes: set) -> Optional[str]:
    for code in known_codes:
        if code in file_path.name:
            return code
    for code in known_codes:
        if code in sample_text[:5000]:
            return code
    return None


def extract_from_pdf(pdf_path: Path, mode: str) -> Tuple[str, Dict]:
    sample_text = ""
    top10_rows: List[Tuple[str, int]] = []
    over_20_rows: List[Dict] = []

    with pdfplumber.open(pdf_path) as pdf:
        for idx, page in enumerate(pdf.pages):
            page_text = page.extract_text() or ""
            if idx < 3:
                sample_text += page_text + "\n"

            if mode == "annual" and ("前十名持有人" in page_text or "持有份额" in page_text):
                for table in page.extract_tables() or []:
                    if not table or len(table) < 2:
                        continue
                    header = "".join(clean_text(c) for c in table[0])
                    if "持有人名称" in header and ("持有份额" in header or "份额" in header):
                        name_col, share_col = None, None
                        for c_idx, cell in enumerate(table[0]):
                            ct = clean_text(cell)
                            if "持有人名称" in ct:
                                name_col = c_idx
                            elif "持有份额" in ct and "比例" not in ct:
                                share_col = c_idx
                        if name_col is not None and share_col is not None:
                            for row in table[1:]:
                                if len(row) <= max(name_col, share_col):
                                    continue
                                h_name = clean_text(row[name_col])
                                h_share = parse_share_int(row[share_col])
                                if h_name and h_share and h_share > 10000:
                                    top10_rows.append((h_name, h_share))

            elif mode == "quarterly" and ("20%" in page_text and "期初份额" in page_text):
                for table in page.extract_tables() or []:
                    if not table or len(table) < 2:
                        continue
                    header = "".join(clean_text(c) for c in table[0])
                    if "期初份额" in header and "期末份额" in header:
                        col_map = {}
                        for c_idx, cell in enumerate(table[0]):
                            ct = clean_text(cell)
                            if "类别" in ct:
                                col_map["type"] = c_idx
                            elif "序号" in ct:
                                col_map["seq"] = c_idx
                            elif "期初份额" in ct:
                                col_map["begin"] = c_idx
                            elif "申购份额" in ct:
                                col_map["sub"] = c_idx
                            elif "赎回份额" in ct:
                                col_map["red"] = c_idx
                            elif "期末份额" in ct:
                                col_map["end"] = c_idx
                        if {"begin", "end"}.issubset(col_map.keys()):
                            for row in table[1:]:
                                b_val = parse_share_int(row[col_map["begin"]])
                                e_val = parse_share_int(row[col_map["end"]])
                                if b_val is None or e_val is None:
                                    continue
                                s_val = parse_share_int(row[col_map["sub"]]) if "sub" in col_map else 0
                                r_val = parse_share_int(row[col_map["red"]]) if "red" in col_map else 0
                                inv_type = clean_text(row[col_map.get("type", 0)]) or "机构"
                                inv_seq = clean_text(row[col_map.get("seq", 1)])
                                over_20_rows.append(
                                    {
                                        "label": f"{inv_type}{inv_seq}",
                                        "begin": b_val,
                                        "sub": s_val or 0,
                                        "red": r_val or 0,
                                        "end": e_val,
                                    }
                                )

    return sample_text, {"top10": top10_rows, "over_20pct": over_20_rows}


def extract_from_xbrl(xml_path: Path, mode: str) -> Tuple[str, Dict]:
    raw_xml = xml_path.read_text(encoding="utf-8", errors="ignore")
    soup = BeautifulSoup(raw_xml, "lxml-xml")
    sample_text = soup.get_text(" ", strip=True)[:5000]

    top10_rows: List[Tuple[str, int]] = []
    over_20_rows: List[Dict] = []

    if mode == "annual":
        name_by_ctx: Dict[str, str] = {}
        share_by_ctx: Dict[str, int] = {}
        for tag in soup.find_all(True):
            tname = tag.name.lower()
            ctx = tag.get("contextRef", "")
            if not ctx:
                continue
            if "holdername" in tname or "chiYouRenMingCheng" in tag.name:
                name_by_ctx[ctx] = clean_text(tag.text)
            elif ("holdshare" in tname or "chiYouFenE" in tag.name) and "ratio" not in tname:
                val = parse_share_int(tag.text)
                if val is not None:
                    share_by_ctx[ctx] = val

        for ctx, h_name in name_by_ctx.items():
            if ctx in share_by_ctx:
                top10_rows.append((h_name, share_by_ctx[ctx]))

    elif mode == "quarterly":
        buckets: Dict[str, Dict] = {}
        for tag in soup.find_all(True):
            tname = tag.name.lower()
            ctx = tag.get("contextRef", "")
            if not ctx:
                continue
            if "singleinvestor" in tname or "danyitouzizhe" in tname:
                buckets.setdefault(ctx, {"label": ctx, "begin": None, "sub": 0, "red": 0, "end": None})
                if "begin" in tname or "qichu" in tname:
                    buckets[ctx]["begin"] = parse_share_int(tag.text)
                elif "subscribe" in tname or "shengou" in tname:
                    buckets[ctx]["sub"] = parse_share_int(tag.text) or 0
                elif "redeem" in tname or "shuhui" in tname:
                    buckets[ctx]["red"] = parse_share_int(tag.text) or 0
                elif "end" in tname or "qimo" in tname:
                    buckets[ctx]["end"] = parse_share_int(tag.text)

        for item in buckets.values():
            if item["begin"] is not None and item["end"] is not None:
                over_20_rows.append(item)

    return sample_text, {"top10": top10_rows, "over_20pct": over_20_rows}


def update_baseline(reports_dir: Path, mode: str, report_date: str, dry_run: bool = False) -> None:
    with open(BASELINE_PATH, "r", encoding="utf-8") as f:
        baseline = json.load(f)

    etf_map = {item["code"]: item for item in baseline["etfs"]}
    known_codes = set(etf_map.keys())
    files = sorted(list(reports_dir.glob("*.pdf")) + list(reports_dir.glob("*.xml")))

    if not files:
        print(f"[INFO] 目录 {reports_dir} 下未发现 .pdf 或 .xml 报告文件。")
        return

    updated_count = 0
    for fpath in files:
        if fpath.suffix.lower() == ".pdf":
            sample_text, extracted = extract_from_pdf(fpath, mode)
        else:
            sample_text, extracted = extract_from_xbrl(fpath, mode)

        code = detect_fund_code(fpath, sample_text, known_codes)
        if not code:
            print(f"[SKIP] 无法从 {fpath.name} 识别监控池内的基金代码。")
            continue

        entry = etf_map[code]
        print(f"\n>>> 处理 [{code}] {entry['name']} ({fpath.name})")

        if mode == "annual":
            top10 = extracted["top10"]
            if not top10:
                print("  [WARN] 未提取到前十名持有人表，请检查 PDF 是否为扫描图片版。")
                continue

            new_buckets = {
                "huijin_investment_shares": 0,
                "huijin_amc_shares": 0,
                "huijin_sma_shares": 0,
                "other_national_team_shares": 0,
                "feeder_fund_shares": 0,
            }
            for h_name, shares in top10:
                field = classify_holder(h_name)
                if field:
                    new_buckets[field] += shares
                    print(f"  [匹配] {h_name} -> {field}: {shares:,} 份")

            for k, new_val in new_buckets.items():
                old_val = entry.get(k, 0)
                if old_val != new_val:
                    print(f"  [变更] {k}: {old_val:,} -> {new_val:,} (Δ {new_val - old_val:+,})")
                    entry[k] = new_val
            updated_count += 1

        elif mode == "quarterly":
            over_20 = extracted["over_20pct"]
            if not over_20:
                print("  [盲区触发] 季报无单一持有人达 20%，已标记 below_20pct_blindspot = True")
                entry["below_20pct_blindspot"] = True
                updated_count += 1
                continue

            entry["below_20pct_blindspot"] = False
            candidate_fields = [
                "huijin_investment_shares",
                "huijin_amc_shares",
                "huijin_sma_shares",
                "other_national_team_shares",
                "feeder_fund_shares",
            ]
            share_to_field = {entry[k]: k for k in candidate_fields if entry.get(k, 0) > 0}

            for row in over_20:
                matched_field = share_to_field.get(row["begin"])
                delta = row["end"] - row["begin"]
                if matched_field:
                    print(
                        f"  [实名勾稽成功] {row['label']} == {matched_field} | "
                        f"期初 {row['begin']:,} -> 期末 {row['end']:,} (当季变动 {delta:+,} 份)"
                    )
                    entry[matched_field] = row["end"]
                else:
                    print(
                        f"  [未精确匹配] {row['label']} 期初 {row['begin']:,} / 期末 {row['end']:,} "
                        f"(请人工核对是否中途拆分或新进)"
                    )
            updated_count += 1

    if updated_count > 0 and not dry_run:
        backup_path = BASELINE_PATH.with_name(
            f"baseline_holdings_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        )
        shutil.copy2(BASELINE_PATH, backup_path)
        if mode == "annual":
            baseline["meta"]["anchor_report_date"] = report_date
        else:
            baseline["meta"]["latest_quarter_date"] = report_date

        with open(BASELINE_PATH, "w", encoding="utf-8") as f:
            json.dump(baseline, f, ensure_ascii=False, indent=2)
        print(f"\n[DONE] 已更新 {updated_count} 只 ETF 底表，旧版已备份至 {backup_path.name}")
    elif dry_run:
        print("\n[DRY-RUN] 演练模式未写入文件。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="解析证监会定期报告并更新国家队持仓底表")
    parser.add_argument("--dir", type=Path, default=Path("reports"), help="报告存放目录")
    parser.add_argument("--mode", choices=["annual", "quarterly"], required=True, help="annual=年报/中报, quarterly=季报")
    parser.add_argument("--date", type=str, required=True, help="报告期截止日，例如 2026-06-30")
    parser.add_argument("--dry-run", action="store_true", help="仅预览变更，不覆盖 JSON")
    args = parser.parse_args()

    update_baseline(args.dir, args.mode, args.date, args.dry_run)
