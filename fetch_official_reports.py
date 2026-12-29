import json
import time
from pathlib import Path
import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}


def main() -> None:
    with open("baseline_holdings.json", "r", encoding="utf-8") as f:
        etfs = json.load(f)["etfs"]

    dirs = {
        "2025_annual": Path("reports/2025_annual"),
        "2026_mid": Path("reports/2026_mid"),
        "2026_q3": Path("reports/2026_q3"),
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    manifest = []
    for e in etfs:
        code = e["code"]
        r = requests.get(
            "https://api.fund.eastmoney.com/f10/JJGG",
            params={"fundcode": code, "pageIndex": 1, "pageSize": 30, "type": 3},
            headers=HEADERS,
            timeout=15,
        )
        items = r.json().get("Data") or []
        picked = {"2025_annual": None, "2026_mid": None, "2026_q3": None}
        for it in items:
            t = it.get("TITLE", "")
            if (
                ("2025年年度报告" in t or "二〇二五年年度报告" in t or "二0二五年年度报告" in t)
                and "摘要" not in t
                and "提示" not in t
                and picked["2025_annual"] is None
            ):
                picked["2025_annual"] = it
            if (
                ("2026年中期报告" in t or "二〇二六年中期报告" in t or "二0二六年中期报告" in t)
                and "摘要" not in t
                and "提示" not in t
                and picked["2026_mid"] is None
            ):
                picked["2026_mid"] = it
            if (
                any(k in t for k in ["2026年第3季度报告", "2026年第三季度报告", "二〇二六年第3季度报告", "二0二六年第3季度报告", "二〇二六年第三季度报告", "二0二六年第三季度报告"])
                and "提示" not in t
                and picked["2026_q3"] is None
            ):
                picked["2026_q3"] = it

        entry = {"code": code, "name": e["name"]}
        for kind, it in picked.items():
            if not it:
                titles = [x.get("TITLE") for x in items[:8]]
                print(f"[MISS] {code} {kind} | {titles}")
                entry[kind] = None
                continue
            ann_id = it["ID"]
            title = it["TITLE"]
            out_dir = dirs[kind]
            short_tag = "annual" if kind == "2025_annual" else ("mid" if kind == "2026_mid" else "q3")
            out_path = out_dir / f"{code}_{short_tag}_{ann_id}.pdf"
            if not out_path.exists() or out_path.stat().st_size < 10000:
                resp = requests.get(f"https://pdf.dfcfw.com/pdf/H2_{ann_id}_1.pdf", headers=HEADERS, timeout=30)
                resp.raise_for_status()
                out_path.write_bytes(resp.content)
            size_b = out_path.stat().st_size
            entry[kind] = {
                "title": title,
                "date": it["PUBLISHDATE"][:10],
                "file": str(out_path),
                "bytes": size_b,
            }
            print(f"[OK] {code} {kind}: {title} ({size_b:,} bytes)")
        manifest.append(entry)
        time.sleep(0.1)

    Path("reports/manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nDone: {len(manifest)} ETFs processed.")


if __name__ == "__main__":
    main()
