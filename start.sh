#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

MODE="streamlit"
DO_FETCH=1

for arg in "$@"; do
  case "${arg}" in
    --html)
      MODE="html"
      ;;
    --no-fetch|--skip-fetch)
      DO_FETCH=0
      ;;
    --help|-h)
      cat <<'USAGE'
用法: bash start.sh [选项]
  (无参数)        拉取最新交易日数据、刷新 docs/index.html，并在 8501 端口启动 Streamlit 看板
  --html          拉取最新交易日数据、刷新 docs/index.html，并在 8080 端口托管两年动态交互 HTML 看板
  --no-fetch      跳过联网拉取，直接使用库中已有历史数据秒开看板
USAGE
      exit 0
      ;;
  esac
done

# 选择 Python 环境（Codespaces 中直接用预装全局 Python；本机自动复用 .venv）
if [[ -n "${CODESPACES:-}" ]]; then
  PY="$(command -v python3 || command -v python)"
elif [[ -x "${SCRIPT_DIR}/.venv/bin/python" ]]; then
  PY="${SCRIPT_DIR}/.venv/bin/python"
elif [[ -x "${SCRIPT_DIR}/../.venv/bin/python" ]]; then
  PY="${SCRIPT_DIR}/../.venv/bin/python"
else
  PY="$(command -v python3 || command -v python)"
fi

# 检查核心依赖，如缺失则自动安装
if ! "${PY}" -c "import akshare, pandas, streamlit, plotly" >/dev/null 2>&1; then
  echo ">>> 检测到依赖未安装，正在自动安装 requirements.txt..."
  "${PY}" -m pip install --upgrade pip
  "${PY}" -m pip install -r requirements.txt
fi

if [[ "${DO_FETCH}" -eq 1 ]]; then
  echo ">>> 正在拉取最新交易日数据并刷新看板..."
  bash "${SCRIPT_DIR}/update_all.sh" || echo "[WARN] 联网拉取失败，将使用已有 etf_tracker.db 启动看板。"
else
  echo ">>> 已跳过联网拉取，直接刷新本地看板数据..."
  "${PY}" apply_verified_baseline.py
  "${PY}" build_dynamic_dashboard.py
fi

if [[ "${MODE}" == "html" ]]; then
  echo ">>> 正在 8080 端口启动两年动态交互看板 (docs/index.html)..."
  echo ">>> Codespaces 请在 PORTS 面板打开 8080 端口；本机请访问 http://localhost:8080"
  exec "${PY}" -m http.server 8080 --bind 0.0.0.0 --directory "${SCRIPT_DIR}/docs"
else
  echo ">>> 正在 8501 端口启动 Streamlit 交互监控看板 (dashboard.py)..."
  echo ">>> Codespaces 会自动弹出 8501 预览窗口；本机请访问 http://localhost:8501"
  export STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
  exec "${PY}" -m streamlit run dashboard.py \
    --server.port 8501 \
    --server.address 0.0.0.0 \
    --server.headless true
fi
