from typing import Dict, List


def match_anonymous_institutions(
    prev_named_holdings: Dict[str, int],
    curr_quarter_anonymous: List[Dict],
) -> List[Dict]:
    """
    将季报匿名代号（机构1、机构2）与上期年报/中报实名持有人期末份额精确勾稽还原。
    """
    share_to_name = {shares: name for name, shares in prev_named_holdings.items()}
    matched_results = []

    for row in curr_quarter_anonymous:
        begin_s = row["begin"]
        end_s = row["end"]
        net_change = end_s - begin_s
        audit_ok = (begin_s + row["sub"] - row["red"]) == end_s
        real_name = share_to_name.get(begin_s, "未匹配(可能为新进或历史已变动)")

        matched_results.append(
            {
                "季报代号": row["label"],
                "还原实名": real_name,
                "期初份额(亿份)": round(begin_s / 1e8, 4),
                "当季净变动(亿份)": round(net_change / 1e8, 4),
                "期末份额(亿份)": round(end_s / 1e8, 4),
                "勾稽校验": "通过" if audit_ok else "异常(检查拆分/折算)",
            }
        )
    return matched_results


if __name__ == "__main__":
    sample_prev = {
        "中央汇金投资有限责任公司": 35655000000,
        "中央汇金资产管理有限责任公司": 37858000000,
    }
    sample_q = [
        {"label": "机构1", "begin": 35655000000, "sub": 0, "red": 5000000000, "end": 30655000000},
        {"label": "机构2", "begin": 37858000000, "sub": 2000000000, "red": 0, "end": 39858000000},
    ]
    for item in match_anonymous_institutions(sample_prev, sample_q):
        print(item)
