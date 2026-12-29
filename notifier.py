import base64
import hashlib
import hmac
import os
import time
from typing import Optional

import pandas as pd
import requests


def _gen_feishu_sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def format_markdown_report(res_df: pd.DataFrame, group_df: pd.DataFrame) -> tuple[str, str]:
    trade_date = res_df["日期"].iloc[0] if not res_df.empty else "未知日期"
    alerts = res_df[res_df["预警信号"] != "-"]
    total_flow = res_df["日净流(亿)"].sum(min_count=1)
    total_amt = res_df["成交额(亿)"].sum()

    has_urgent = any(
        any(k in sig for k in ["硬倒挂", "扣联接倒挂", "护盘", "降温", "换手"])
        for sig in alerts["预警信号"]
    )
    prefix = "🚨【异动预警】" if has_urgent else "📊【日常简报】"
    title = f"{prefix}国家队核心宽基ETF追踪 ({trade_date})"

    lines = [
        f"**交易日期：** {trade_date}",
        f"**核心13只合计净流：** `{total_flow:+.2f} 亿元` | **合计成交额：** `{total_amt:.1f} 亿元`",
        "",
    ]

    if not alerts.empty:
        lines.append("**⚡ 触发异动信号明细：**")
        for _, r in alerts.iterrows():
            lines.append(
                f"- **{r['名称']}({r['代码']})**：{r['预警信号']} "
                f"（日净流 `{r['日净流(亿)']:+.2f}亿`，量比 `{r['20日量比']:.2f}x`，折溢价 `{r['折溢价(%)']:+.2f}%`）"
            )
        lines.append("")
    else:
        lines.append("✅ 今日核心宽基未触发份额倒挂或 2.5 倍以上放量申赎预警。\n")

    lines.append("**📌 分指数资金流汇总（剔除跨产品调仓干扰）：**")
    for _, g in group_df.iterrows():
        flow_val = g["日净流合计_亿"]
        flow_str = f"{flow_val:+.2f}亿" if pd.notna(flow_val) else "首日建库中"
        lines.append(
            f"- **{g['指数']}**：日净流 `{flow_str}` | 成交 `{g['成交额合计_亿']:.1f}亿` | 均量比 `{g['平均20日量比']:.2f}x`"
        )

    return title, "\n".join(lines)


def send_feishu_card(title: str, md_content: str, webhook_url: str, secret: Optional[str] = None) -> None:
    is_alert = "异动预警" in title
    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "red" if is_alert else "blue",
            },
            "elements": [
                {"tag": "markdown", "content": md_content},
                {
                    "tag": "note",
                    "elements": [
                        {"tag": "plain_text", "content": "数据口径：上交所/深交所份额 + 证监会法定持仓锚定（T+1份额校验）"}
                    ],
                },
            ],
        },
    }
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = _gen_feishu_sign(secret, ts)

    resp = requests.post(webhook_url, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code", 0) != 0:
        raise RuntimeError(f"飞书推送返回异常: {data}")
    print("[OK] 飞书卡片推送成功。")


def send_wecom_markdown(title: str, md_content: str, webhook_url: str) -> None:
    payload = {
        "msg_type": "markdown",
        "markdown": {"content": f"### {title}\n{md_content}"},
    }
    resp = requests.post(webhook_url, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if data.get("errcode", 0) != 0:
        raise RuntimeError(f"企业微信推送返回异常: {data}")
    print("[OK] 企业微信推送成功。")


def dispatch_notifications(res_df: pd.DataFrame, group_df: pd.DataFrame) -> None:
    title, md_content = format_markdown_report(res_df, group_df)

    feishu_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    feishu_secret = os.getenv("FEISHU_SECRET", "").strip() or None
    wecom_url = os.getenv("WECOM_WEBHOOK_URL", "").strip()

    if feishu_url:
        send_feishu_card(title, md_content, feishu_url, feishu_secret)
    if wecom_url:
        send_wecom_markdown(title, md_content, wecom_url)
    if not feishu_url and not wecom_url:
        print("[INFO] 未检测到 Webhook 环境变量，跳过远程推送。")
