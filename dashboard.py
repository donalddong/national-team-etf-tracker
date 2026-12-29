import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st


DB_PATH = Path("etf_tracker.db")
BASELINE_PATH = Path("baseline_holdings.json")

st.set_page_config(
    page_title="国家队核心宽基 ETF 追踪看板",
    page_icon="📊",
    layout="wide",
)


@st.cache_data(ttl=300)
def load_data():
    if not DB_PATH.exists():
        return pd.DataFrame(), pd.DataFrame(), {}

    with open(BASELINE_PATH, "r", encoding="utf-8") as f:
        base_raw = json.load(f)
    base_df = pd.DataFrame(base_raw["etfs"])
    base_df["nt_base_shares"] = (
        base_df["huijin_investment_shares"]
        + base_df["huijin_amc_shares"]
        + base_df["huijin_sma_shares"]
        + base_df["other_national_team_shares"]
    )
    base_df["floor_with_feeder"] = base_df["nt_base_shares"] + base_df["feeder_fund_shares"]

    conn = sqlite3.connect(DB_PATH)
    hist_df = pd.read_sql_query(
        "SELECT * FROM etf_daily_metrics ORDER BY code, trade_date ASC", conn
    )
    conn.close()

    if hist_df.empty:
        return hist_df, base_df, base_raw.get("meta", {})

    hist_df["trade_date"] = pd.to_datetime(hist_df["trade_date"])
    hist_df["nav_used"] = hist_df["nav"].fillna(hist_df["close_price"])

    hist_df = hist_df.sort_values(["code", "trade_date"]).copy()
    hist_df["delta_shares"] = hist_df.groupby("code")["total_shares"].diff()
    hist_df["net_flow_yi"] = (hist_df["delta_shares"] * hist_df["nav_used"]) / 1e8
    hist_df["ma20_amount"] = hist_df.groupby("code")["amount_yuan"].transform(
        lambda s: s.shift(1).rolling(20, min_periods=3).mean()
    )
    hist_df["vol_ratio_20d"] = hist_df["amount_yuan"] / hist_df["ma20_amount"]
    hist_df["aum_yi"] = (hist_df["total_shares"] * hist_df["nav_used"]) / 1e8
    return hist_df, base_df, base_raw.get("meta", {})


hist_df, base_df, meta = load_data()

st.title("📊 中国国家队核心宽基 ETF 持仓与资金流看板")
if hist_df.empty:
    st.warning("尚未检测到本地历史数据库 `etf_tracker.db`，请先运行 `python national_team_etf_monitor.py`。")
    st.stop()

all_dates = sorted(hist_df["trade_date"].dt.date.unique())
with st.sidebar:
    st.header("筛选与锚点信息")
    st.caption(f"年报/中报基准日：{meta.get('anchor_report_date', '未设置')}")
    st.caption(f"最新季报校准日：{meta.get('latest_quarter_date', '未设置')}")

    if len(all_dates) >= 2:
        default_start = all_dates[max(0, len(all_dates) - 60)]
        date_range = st.date_input(
            "观察区间",
            value=(default_start, all_dates[-1]),
            min_value=all_dates[0],
            max_value=all_dates[-1],
        )
    else:
        date_range = (all_dates[0], all_dates[-1])

    all_groups = sorted(hist_df["index_group"].dropna().unique().tolist())
    selected_groups = st.multiselect("跟踪指数分组", all_groups, default=all_groups)

start_d, end_d = date_range if isinstance(date_range, tuple) and len(date_range) == 2 else (all_dates[0], all_dates[-1])
filtered = hist_df[
    (hist_df["trade_date"].dt.date >= start_d)
    & (hist_df["trade_date"].dt.date <= end_d)
    & (hist_df["index_group"].isin(selected_groups))
].copy()

latest_date = filtered["trade_date"].max()
latest_snap = filtered[filtered["trade_date"] == latest_date].merge(
    base_df[["code", "nt_base_shares", "floor_with_feeder", "feeder_fund_shares", "below_20pct_blindspot"]],
    on="code",
    how="left",
)

k1, k2, k3, k4 = st.columns(4)
k1.metric("最新快照日期", latest_date.strftime("%Y-%m-%d"))
k2.metric("监控池总规模", f"{latest_snap['aum_yi'].sum():,.1f} 亿元")
daily_net = latest_snap["net_flow_yi"].sum(min_count=1)
k3.metric("最新单日净申赎", f"{daily_net:+.2f} 亿元" if pd.notna(daily_net) else "首日建库")
period_net = filtered["net_flow_yi"].sum(min_count=1)
k4.metric("所选区间累计净流", f"{period_net:+.2f} 亿元" if pd.notna(period_net) else "0.00 亿元")

st.divider()

tab1, tab2, tab3 = st.tabs(
    ["📈 分指数资金流曲线", "🛡️ 份额倒挂安全垫", "🔥 同步放量与折溢价热力图"]
)

with tab1:
    st.subheader("分指数累计净申赎曲线（亿元）")
    grp_daily = (
        filtered.groupby(["trade_date", "index_group"], as_index=False)["net_flow_yi"]
        .sum(min_count=1)
        .sort_values("trade_date")
    )
    grp_daily["cum_flow_yi"] = grp_daily.groupby("index_group")["net_flow_yi"].cumsum()

    fig_cum = px.line(
        grp_daily,
        x="trade_date",
        y="cum_flow_yi",
        color="index_group",
        markers=True,
        labels={"trade_date": "日期", "cum_flow_yi": "累计净申赎 (亿元)", "index_group": "指数分组"},
    )
    fig_cum.add_hline(y=0, line_dash="dash", line_color="gray")
    st.plotly_chart(fig_cum, width="stretch")

    st.subheader("每日净申赎柱状图（按指数堆叠）")
    fig_bar = px.bar(
        grp_daily,
        x="trade_date",
        y="net_flow_yi",
        color="index_group",
        labels={"trade_date": "日期", "net_flow_yi": "当日净流 (亿元)", "index_group": "指数分组"},
    )
    st.plotly_chart(fig_bar, width="stretch")

with tab2:
    st.subheader("份额倒挂安全垫监测（当前总份额 vs 法定持仓底线）")
    st.caption(
        "若绿色（当前全市场总份额）跌破红色（国家队上期实锤份额），即触发数学硬倒挂；"
        "跌破橙色（国家队+联接基金底仓）提示大概率减持。若底表尚未填入非零份额，将仅展示当前总份额与 20% 盲区上限。"
    )

    cushion_df = latest_snap.copy()
    cushion_df["label"] = cushion_df["name"] + " (" + cushion_df["code"] + ")"
    cushion_df["cur_yi"] = cushion_df["total_shares"] / 1e8
    cushion_df["nt_yi"] = cushion_df["nt_base_shares"] / 1e8
    cushion_df["floor_yi"] = cushion_df["floor_with_feeder"] / 1e8
    cushion_df["cushion_yi"] = cushion_df["cur_yi"] - cushion_df["floor_yi"]
    cushion_df = cushion_df.sort_values("cur_yi", ascending=True)

    fig_cushion = go.Figure()
    fig_cushion.add_trace(
        go.Bar(
            y=cushion_df["label"],
            x=cushion_df["cur_yi"],
            name="当前全市场总份额 (亿份)",
            orientation="h",
            marker_color="#2E86AB",
            opacity=0.85,
        )
    )
    if cushion_df["nt_yi"].sum() > 0:
        fig_cushion.add_trace(
            go.Scatter(
                y=cushion_df["label"],
                x=cushion_df["nt_yi"],
                name="国家队底仓硬底线 (亿份)",
                mode="markers",
                marker=dict(color="#D62828", size=12, symbol="line-ns-open", line=dict(width=3)),
            )
        )
        fig_cushion.add_trace(
            go.Scatter(
                y=cushion_df["label"],
                x=cushion_df["floor_yi"],
                name="含联接基金底线 (亿份)",
                mode="markers",
                marker=dict(color="#F77F00", size=11, symbol="diamond"),
            )
        )

    fig_cushion.update_layout(
        height=520,
        xaxis_title="份额规模（亿份）",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    st.plotly_chart(fig_cushion, width="stretch")

    display_cols = cushion_df[
        ["index_group", "code", "name", "cur_yi", "nt_yi", "floor_yi", "cushion_yi", "below_20pct_blindspot"]
    ].rename(
        columns={
            "index_group": "指数",
            "code": "代码",
            "name": "名称",
            "cur_yi": "当前总份额(亿份)",
            "nt_yi": "国家队底仓(亿份)",
            "floor_yi": "含联接底线(亿份)",
            "cushion_yi": "剩余安全垫(亿份)",
            "below_20pct_blindspot": "低于20%季报盲区",
        }
    )
    st.dataframe(display_cols.round(2), width="stretch", hide_index=True)

with tab3:
    st.subheader("跨标的同步放量热力图（20日成交额倍数）")
    st.caption("同一交易日内若多只同指数 ETF 同时呈现深红色（量比大于 2.5 倍），高度疑似大资金同步扫货或减持。")

    filtered["etf_label"] = filtered["index_group"] + " | " + filtered["code"] + " " + filtered["name"]
    filtered["date_str"] = filtered["trade_date"].dt.strftime("%Y-%m-%d")

    pivot_vol = filtered.pivot_table(
        index="etf_label", columns="date_str", values="vol_ratio_20d", aggfunc="last"
    )

    if pivot_vol.empty:
        st.info("需累积至少 4 个交易日历史记录后才可计算 20 日量比热力图（当前为建库初期）。")
    else:
        fig_heat = px.imshow(
            pivot_vol,
            aspect="auto",
            color_continuous_scale="YlOrRd",
            zmin=0.5,
            zmax=4.0,
            labels=dict(x="交易日期", y="宽基 ETF", color="20日量比"),
        )
        fig_heat.update_layout(height=500)
        st.plotly_chart(fig_heat, width="stretch")

    st.subheader("最新交易日成交额、折溢价与资金流散点对照")
    scatter_df = latest_snap.copy()
    if scatter_df["net_flow_yi"].isna().all():
        st.info("首日建库尚无前一日份额基线，净申赎暂以 0 展示；持续运行 2 个交易日后将自动显示真实净申赎。")
        scatter_df["net_flow_yi"] = 0.0
    fig_scatter = px.scatter(
        scatter_df,
        x="premium_rate_pct",
        y="net_flow_yi",
        size=scatter_df["amount_yuan"].clip(lower=1e7) / 1e8,
        color="index_group",
        hover_name="name",
        hover_data=["code", "vol_ratio_20d"],
        labels={
            "premium_rate_pct": "收盘折溢价率 (%)",
            "net_flow_yi": "当日估算净申赎 (亿元)",
            "index_group": "指数分组",
        },
    )
    fig_scatter.add_vline(x=0, line_dash="dash", line_color="gray")
    fig_scatter.add_hline(y=0, line_dash="dash", line_color="gray")
    st.plotly_chart(fig_scatter, width="stretch")
