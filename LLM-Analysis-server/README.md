# LLM-Analysis-Server

基于 FastAPI 的后端，封装仓库内已有的 `code-review-mvp` 审查核心
（`scan → evidence → prompt → LLM → validate`），通过 SQLite 持久化审查任务、
批次、Tier B、运行留痕与评测结果，并向前端提供 REST 接口。

## 目录结构

```
LLM-Analysis-server/
├── app/
│   ├── main.py                 # FastAPI 入口、CORS、路由注册、lifespan
│   ├── core/
│   │   ├── config.py           # pydantic-settings（LLM_ANALYSIS_ 前缀）
│   │   ├── database.py         # SQLModel engine / Session / WAL
│   │   └── logging.py          # loguru
│   ├── models/
│   │   ├── review.py           # ReviewTask 表（批次/Tier B/回放/规则开关）
│   │   └── eval.py             # EvalRun + EvalSample 表
│   ├── schemas/review.py       # 请求/响应模型
│   ├── services/
│   │   ├── core_bridge.py      # 以别名加载 code-review-mvp，避免 app 包冲突
│   │   ├── review_service.py   # 任务创建（单文件/目录批次/replay）、Tier B 后台补投
│   │   └── eval_service.py     # B1/B2/B3 批次评测、断点续跑、CSV 导出
│   └── api/
│       ├── deps.py
│       └── routes/
│           ├── health.py
│           ├── reviews.py      # /api/review、/api/reviews、/api/evidence、replay
│           └── eval.py         # /api/eval（run/runs/samples/metrics/csv/resume）
├── tests/test_api.py
├── requirements.txt
└── .env.example
```

## 快速启动

```powershell
cd LLM-Analysis-server
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env    # 按需修改
uvicorn app.main:app --reload --port 8000
```

审查核心自身的 `DEEPSEEK_API_KEY`、`SEMGREP_BIN` 等配置仍放在
`code-review-mvp/.env` 中，由核心自己的 `config.py` 读取。也可以直接使用
`code-review-mvp/.venv` 运行本服务（已包含全部依赖）：

```powershell
cd LLM-Analysis-server
..\code-review-mvp\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

启动后可访问 `http://127.0.0.1:8000/docs` 查看接口文档。

## 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查、核心是否可用 |
| POST | `/api/review` | 提交审查：`multipart/form-data` 的 `file`（可带 `disabled_rule_ids`），或 JSON `{"path": "samples/BuggyService.java", "disabled_rule_ids": [...]}`；路径可为单个 `.java` 或目录（目录递归展开为批次，最多 100 个文件） |
| POST | `/api/review/replay` | 离线缓存回放：`{"run_id": "..."}` 或 `{"run_dir": "..."}`，不调用 Semgrep/模型，优先复用 `tier_b.json` |
| GET | `/api/review/{task_id}` | 任务进度 + 审查结果 + 校验报告 + 证据池 + 产物列表 |
| GET | `/api/review/{task_id}/source` | 读取被审查的源代码 |
| GET | `/api/review/{task_id}/artifacts/{name}` | 下载运行产物（evidence/prompt/meta/result 等） |
| GET | `/api/evidence/{task_id}` | 证据池原始 JSON |
| GET | `/api/reviews?limit=20&offset=0&status=&batch_id=` | 审查历史（可按批次过滤） |
| POST | `/api/eval/run` | 创建批量评测（B1/B2/B3），后台执行；返回 202 + EvalRun |
| GET | `/api/eval/runs?limit=&offset=&status=` | 评测批次历史 |
| GET | `/api/eval/{eval_id}` | 评测批次详情（进度 + 聚合指标 + CSV 路径） |
| GET | `/api/eval/{eval_id}/samples` | 逐样本评测状态/指标/明细 |
| GET | `/api/eval/{eval_id}/metrics` | 聚合指标 JSON |
| GET | `/api/eval/{eval_id}/csv` | 下载 `metrics.csv`（逐样本 8 指标 + 元数据 + 聚合行） |
| POST | `/api/eval/{eval_id}/resume` | 断点续跑（仅重跑非 completed 样本） |

## 任务执行流程

1. `POST /api/review` 创建 `ReviewTask`（pending），文件保存到 `data/uploads/<task_id>/`，
   或直接使用给定路径（相对路径以 `code-review-mvp` 为基准）；目录会递归收集 `.java` 并创建共享 `batch_id` 的多个任务；规则开关写入任务并传到核心。
2. `BackgroundTasks` 先执行 `review_service.run_review_task`（信号量控制并发，默认 2），再执行 `run_tier_b_task` 补投 Tier B。
3. 通过 `core_bridge.run_core_review` 调用 `review_file(target, runs_root=data/runs, disabled_rule_ids=...)`。
4. 从运行产物 `result.json`、`meta.json`、`evidence.json` 读取结果写入数据库，状态变为
   `completed` / `failed`；Tier B 有独立的 `tier_b_status` 与错误，不改变 Tier A 状态。
5. 前端轮询 `GET /api/review/{task_id}` 获取 A 级结果与 Tier B 状态；Tier B 卡片折叠展示且不计入 A 级指标。
6. 评测：`POST /api/eval/run` 创建 `EvalRun` 与逐样本 `EvalSample`，后台并发（默认 2）调用核心 `evaluate_one`，逐样本落库并写 `metrics.csv`；服务重启后未完成样本保留，可通过 `resume` 只重跑未完成项。

## 后续扩展点

- **数据库迁移**：当前 `SQLModel.metadata.create_all` 自动建表，`database.py` 中做幂等列迁移；结构稳定后引入 Alembic。
- **认证与多用户**：当前为单机单用户 MVP，无鉴权。

## 运行测试

```powershell
cd LLM-Analysis-server
..\code-review-mvp\.venv\Scripts\python.exe -m pytest -q
```
