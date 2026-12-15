# LLM-Analysis-Server

基于 FastAPI 的后端框架，封装仓库内已有的 `code-review-mvp` 审查核心
（`scan → evidence → prompt → LLM → validate`），通过 SQLite 持久化审查任务，
并提供前端所需的 REST 接口。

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
│   │   ├── review.py           # ReviewTask 表
│   │   └── eval.py             # EvalRun 表（评测占位）
│   ├── schemas/review.py       # 请求/响应模型
│   ├── services/
│   │   ├── core_bridge.py      # 以别名加载 code-review-mvp，避免 app 包冲突
│   │   ├── review_service.py   # 任务创建、后台执行、产物读取
│   │   └── eval_service.py     # 评测指标引擎扩展点（占位）
│   └── api/
│       ├── deps.py
│       └── routes/
│           ├── health.py
│           ├── reviews.py      # /api/review、/api/reviews、/api/evidence
│           └── eval.py         # /api/eval（占位）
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
| POST | `/api/review` | 提交审查：`multipart/form-data` 的 `file`，或 JSON `{"path": "samples/BuggyService.java"}` |
| GET | `/api/review/{task_id}` | 任务进度 + 审查结果 + 校验报告 + 证据池 + 产物列表 |
| GET | `/api/review/{task_id}/source` | 读取被审查的源代码 |
| GET | `/api/review/{task_id}/artifacts/{name}` | 下载运行产物（evidence/prompt/meta/result 等） |
| GET | `/api/evidence/{task_id}` | 证据池原始 JSON |
| GET | `/api/reviews?limit=20&offset=0&status=` | 审查历史 |
| POST | `/api/eval/run` | 预留：触发批量评测（当前返回 501） |
| GET | `/api/eval/{eval_id}` | 预留：评测任务详情 |
| GET | `/api/eval/{eval_id}/metrics` | 预留：指标 CSV（当前返回 501） |

## 任务执行流程

1. `POST /api/review` 创建 `ReviewTask`（pending），文件保存到 `data/uploads/<task_id>/`，
   或直接使用给定路径（相对路径以 `code-review-mvp` 为基准）。
2. `BackgroundTasks` 调用 `review_service.run_review_task`；信号量控制并发（默认 2）。
3. 通过 `core_bridge.run_core_review` 调用 `review_file(target, runs_root=data/runs)`。
4. 从运行产物 `result.json`、`meta.json`、`evidence.json` 读取结果写入数据库，状态变为
   `completed` / `failed`。
5. 前端轮询 `GET /api/review/{task_id}` 获取进度与结果。

## 后续扩展点

- **指标引擎**：实现 `app/services/eval_service.py` 中的 `compute_metrics()`，接入
  `/api/eval/run`、`/api/eval/{eval_id}/metrics`（需求文档第 5.2 节八项指标）。
- **Tier B**：在核心中增加独立调用后，在结果 schema 与前端折叠区展示。
- **数据库迁移**：当前 `SQLModel.metadata.create_all` 自动建表；结构稳定后引入 Alembic。

## 运行测试

```powershell
cd LLM-Analysis-server
..\code-review-mvp\.venv\Scripts\python.exe -m pytest -q
```
