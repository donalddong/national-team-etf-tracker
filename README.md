# 国家队核心宽基 ETF 持仓与动态资金流追踪系统

覆盖中央汇金全量实名持仓的 **23 只 ETF**（中央汇金投资 21 只 ∪ 中央汇金资产 15 只），内置已回填完毕的 **2025–2026 两年（482+ 交易日）**日频数据库 `etf_tracker.db`，实现**低频法定报告定锚 + 高频份额与量比交叉验证**的双层追踪体系。

---

## 一、GitHub Codespaces 一键开箱运行（推荐）

仓库已内置 [.devcontainer/devcontainer.json](.devcontainer/devcontainer.json)，新建 Codespaces 后会自动安装全部 Python 依赖并配置端口转发：

1. 在 GitHub 仓库页面点击右上角 **`<> Code` → `Codespaces` → `Create codespace on main`**；
2. 等待容器初始化完毕（自动执行 `pip install -r requirements.txt` 与台账生成）；
3. 在终端执行以下任一命令即可一键启动看板（Codespaces 会自动弹出网页预览）：

```bash
# 方案 A：拉取最新交易日数据 + 启动 Streamlit 多维看板（8501 端口）
bash start.sh

# 方案 B：拉取最新交易日数据 + 启动两年动态交互 HTML 看板（8080 端口，推荐！）
bash start.sh --html

# 方案 C：跳过联网拉取，直接用库中已有的 2025-2026 历史数据秒开看板
bash start.sh --no-fetch
bash start.sh --html --no-fetch
```

---

## 二、零服务器全自动托管：GitHub Actions + GitHub Pages

- **自动每日抓取**：[.github/workflows/daily_etf_monitor.yml](.github/workflows/daily_etf_monitor.yml) 已设为每个工作日北京时间 **`08:40`** 自动抓取最新交易日 23 只 ETF 沪深份额、行情与净值，刷新 `etf_tracker.db` 与 `docs/index.html` 并提交回仓库（也可在 `Actions` 页签随时点击 **`Run workflow`** 手动触发）。
- **开启在线看板网址**：在仓库 `Settings → Pages` 中将 `Source` 设为 **`Deploy from a branch`**，分支选 **`main`**、目录选 **`/docs`**，保存后即可直接用浏览器访问永久在线的两年动态看板。
- **开启飞书 / 企微预警推送（可选）**：在 `Settings → Secrets and variables → Actions` 中添加 `FEISHU_WEBHOOK_URL`（可选 `FEISHU_SECRET`）或 `WECOM_WEBHOOK_URL`，并在 `Settings → Actions → General → Workflow permissions` 勾选 **`Read and write permissions`**。

---

## 三、本机 / Docker 一键运行

```bash
# 本机（macOS / Linux / WSL）
bash start.sh          # Streamlit 看板 (http://localhost:8501)
bash start.sh --html   # 两年动态 HTML 看板 (http://localhost:8080)

# 仅刷新数据不启看板
bash update_all.sh

# 补抓历史区间（如需重跑 2025-2026 全量回填）
python backfill_2025_2026.py

# Docker 一键启动
docker build -t national-team-etf-tracker .
docker run -p 8501:8501 national-team-etf-tracker
```

---

## 四、核心目录结构

```text
national-team-etf-tracker/
├── .devcontainer/devcontainer.json # GitHub Codespaces 自动环境与端口配置
├── .github/workflows/
│   └── daily_etf_monitor.yml       # 工作日 08:40 BJT 自动更新与看板刷新流水线
├── docs/index.html                 # 两年动态交互式 HTML 看板（可直接托管 GitHub Pages）
├── start.sh                        # 一键启动脚本（支持 Streamlit / HTML / --no-fetch）
├── update_all.sh                   # 一键增量更新脚本（拉数据 + 审计 + 刷看板）
├── baseline_holdings.json          # 23 只汇金全量持仓法定底表（2025年报实名精确到单份）
├── etf_tracker.db                  # 2025-2026 全量 SQLite 日频数据库（482+ 交易日）
├── national_team_etf_monitor.py    # 每日沪深份额/行情/净值抓取与信号检测引擎
├── apply_verified_baseline.py      # 23 只四重交叉验证与 Q4 累计净流台账生成
├── build_dynamic_dashboard.py      # 两年动态时间序列与异动台账构建器
├── backfill_2025_2026.py           # 2025-2026 两年全量历史回填工具
├── dashboard.py                    # Streamlit + Plotly 交互式监控看板
├── notifier.py                     # 飞书 / 企业微信异动简报推送模块
├── Dockerfile                      # 容器化一键运行镜像定义
└── requirements.txt                # Python 依赖清单
```
