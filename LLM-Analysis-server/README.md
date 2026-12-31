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
│   │   ├── review_service.py   # 任务创建（单文件/目录批次/diff/replay）、Tier B 后台补投
│   │   └── eval_service.py     # B1/B2/B3 批次评测、断点续跑、CSV 导出
│   └── api/
│       ├── deps.py
│       └── routes/
│           ├── health.py
│           ├── reviews.py      # /api/review、/api/reviews、/api/evidence、replay
│           └── eval.py         # /api/eval（run/runs/samples/metrics/csv/resume）
├── tests/test_api.py
├── tests/test_core_bridge.py
├── tests/test_review_model.py
├── tests/test_review_service_diff.py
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
| POST | `/api/review` | 提交审查：`multipart/form-data` 的 `file`（可带 `disabled_rule_ids`），或 JSON `{"path": "samples/BuggyService.java", "disabled_rule_ids": [...]}`；路径可为单个 `.java` 或目录（目录递归展开为批次，最多 100 个文件）。**diff 模式**见下文“增量 diff 审查” |
| POST | `/api/review/replay` | 离线缓存回放：`{"run_id": "..."}` 或 `{"run_dir": "..."}`，不调用 Semgrep/模型，优先复用 `tier_b.json`；diff 运行会保留 `review_mode`、`repo_root` 与 `diff.json` 产物 |
| GET | `/api/review/{task_id}` | 任务进度 + 审查结果 + 校验报告 + 证据池 + 产物列表 |
| GET | `/api/review/{task_id}/source` | 读取被审查的源代码 |
| GET | `/api/review/{task_id}/artifacts/{name}` | 下载运行产物（evidence/prompt/meta/result；diff 单文件任务另有 `diff.json`） |
| GET | `/api/evidence/{task_id}` | 证据池原始 JSON |
| GET | `/api/reviews?limit=20&offset=0&status=&batch_id=` | 审查历史（可按批次过滤） |
| POST | `/api/eval/run` | 创建批量评测（B1/B2/B3），后台执行；返回 202 + EvalRun |
| GET | `/api/eval/runs?limit=&offset=&status=` | 评测批次历史 |
| GET | `/api/eval/{eval_id}` | 评测批次详情（进度 + 聚合指标 + CSV 路径） |
| GET | `/api/eval/{eval_id}/samples` | 逐样本评测状态/指标/明细 |
| GET | `/api/eval/{eval_id}/metrics` | 聚合指标 JSON |
| GET | `/api/eval/{eval_id}/csv` | 下载 `metrics.csv`（逐样本 8 指标 + 元数据 + 聚合行） |
| POST | `/api/eval/{eval_id}/resume` | 断点续跑（仅重跑非 completed 样本） |

## 增量 diff 审查

`POST /api/review` 在原有整文件审查之外支持 diff 审查，请求必须提供以下**补丁来源之一**：

- JSON `diff_text`，或 `multipart/form-data` 的 `diff` 文件（也接受文本字段 `diff_text`）；
- 同时提供 `base` + `head`：服务端在 `repo_root` 指向的 git 仓库执行 `git diff base...head` 解析补丁。

可选参数：`repo_root`（diff 模式专用，相对路径以 `code-review-mvp` 为基准）、
`diff_context_lines`（非负整数，证据行号与新增行的容差，默认由核心 `DIFF_CONTEXT_LINES` 决定，缺省 0）、
`disabled_rule_ids`，以及 `path`（仅对单个 `.java` 文件生效，进入核心的单文件 diff 模式并额外产出 `diff.json`）。

典型请求：

```bash
# JSON + 补丁文本，批量审查 diff 中所有可审查的 Java 文件
curl.exe -X POST http://127.0.0.1:8000/api/review \
  -H "Content-Type: application/json" \
  -d '{"diff_text": "--- a/src/Demo.java\n+++ b/src/Demo.java\n@@ -1,2 +1,2 @@\n x\n-old\n+new\n", "repo_root": "D:/repo", "diff_context_lines": 1}'

# git 基线
curl.exe -X POST http://127.0.0.1:8000/api/review \
  -H "Content-Type: application/json" \
  -d '{"base": "HEAD~1", "head": "HEAD", "repo_root": "D:/repo"}'

# multipart 上传补丁文件 + 单文件目标
curl.exe -X POST http://127.0.0.1:8000/api/review \
  -F "diff=@changes.patch" -F "path=src/Demo.java" -F "repo_root=D:/repo"
```

响应为 `ReviewCreated`，除任务字段外包含 `entries` 数组，逐项给出每个 diff 文件的状态：

- `status: "reviewed"`：已创建任务，`task_id` 指向对应任务；
- `status: "skipped"`：未创建任务，`reason` 为 `deleted`、`binary`、`not_java` 或 `no_added_lines`；
- `status: "failed"`：文件路径非法或源文件缺失，`reason` 为 `invalid_path` / `missing_file`，`error` 给出原因，不会导致整个批次失败。

行为说明：

1. 解析补丁后只保留新增行所在的 Java 文件；纯删除、二进制、非 Java 文件自动跳过。
2. 批量模式（未提供 `path`）为每个可审查 Java 文件创建独立任务并共享 `batch_id`；单文件模式（提供 `path`）仅审查指定文件，并把 `diff.json` 写入运行目录，`meta.json` 增加 `diff` 字段。请求直接提供 `diff_text` / multipart diff 文件时，补丁原文会落盘到 `data/diffs/<id>.patch`（`base`+`head` 由 git 现场计算，不额外落盘）。
3. 每个 diff 任务都会注册 Tier A 与 Tier B 两次后台执行，Tier B 独立记录状态（`tier_b_status`），失败不影响 Tier A。
4. 核心证据会按 `diff_context_lines` 与新增行过滤；无命中的证据不会进入提示词。
5. 回放 diff 运行（`POST /api/review/replay`）不调用 Semgrep/模型，仍可从 `artifacts/diff.json` 下载补丁元数据。

服务端相关配置（`.env`，前缀 `LLM_ANALYSIS_`）：`MAX_DIFF_MB`（默认 10，补丁大小上限）、
`DATA_DIR`（默认 `data/`，其下自动创建 `runs/`、`uploads/`、`diffs/`）。

## 任务执行流程

1. `POST /api/review` 创建 `ReviewTask`（pending），文件保存到 `data/uploads/<task_id>/`，
   或直接使用给定路径（相对路径以 `code-review-mvp` 为基准）；目录会递归收集 `.java` 并创建共享 `batch_id` 的多个任务；diff 模式会解析补丁、保存补丁文件并为可审查 Java 文件创建共享 `batch_id` 的任务；规则开关写入任务并传到核心。
2. `BackgroundTasks` 先执行 `review_service.run_review_task`（信号量控制并发，默认 2），再执行 `run_tier_b_task` 补投 Tier B。
3. 通过 `core_bridge.run_core_review` 调用 `review_file(target, runs_root=data/runs, disabled_rule_ids=..., diff=..., diff_context_lines=..., repo_root=...)`；diff 模式按任务保存的 `diff_json` 重建核心 `DiffFile`，并在单文件模式下把 `diff.json` 记为产物。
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
