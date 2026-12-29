#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

# 自动探测 Python 解释器（兼容 Codespaces / GitHub Actions / 本地 venv / 系统 Python）
if [[ -x "${SCRIPT_DIR}/.venv/bin/python" ]]; then
  PY="${SCRIPT_DIR}/.venv/bin/python"
elif [[ -x "${SCRIPT_DIR}/../.venv/bin/python" ]]; then
  PY="${SCRIPT_DIR}/../.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  PY="$(command -v python)"
fi

echo ">>> 使用解释器: ${PY}"
echo ">>> [1/3] 拉取最新交易日 23 只汇金持仓 ETF 份额、行情与净值..."
"${PY}" national_team_etf_monitor.py

echo ">>> [2/3] 刷新四重交叉验证与 Q4 累计净流台账..."
"${PY}" apply_verified_baseline.py

echo ">>> [3/3] 重算动态时间序列与异动台账并刷新看板..."
"${PY}" build_dynamic_dashboard.py

echo ">>> [DONE] 数据库 (etf_tracker.db) 与动态看板 (docs/index.html) 已全部更新完成。"
