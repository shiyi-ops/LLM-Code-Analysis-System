#!/usr/bin/env bash
set -euo pipefail
cd "F:/desktop/Graduation Project"
mkdir -p code-review-mvp
cd code-review-mvp
mkdir -p app samples/ground_truth rules tests static/monaco vendor/semgrep-rules data

echo "[1/4] create venv"
py -3.11 -m venv .venv
PY=".venv/Scripts/python.exe"
"$PY" -V

echo "[2/4] upgrade pip"
"$PY" -m pip install -q -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple

echo "[3/4] install deps"
"$PY" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  "semgrep>=1.112,<2" \
  fastapi "uvicorn[standard]" jinja2 python-multipart \
  openai instructor tenacity \
  pydantic pydantic-settings sqlmodel \
  pandas matplotlib loguru pytest httpx javalang

echo "[4/4] smoke"
.venv/Scripts/semgrep.exe --version
"$PY" -c "import numpy, sys; print('semgrep import check skipped'); import pydantic, fastapi; print('pydantic', pydantic.VERSION, '| fastapi', fastapi.__version__)"

echo "DONE"
