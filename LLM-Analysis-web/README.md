# LLM-Analysis-web

基于 Vue 3 + Vite + TypeScript + Element Plus + Monaco Editor 的前端框架，
对接 `LLM-Analysis-server` 的 FastAPI 接口。

## 目录结构

```
LLM-Analysis-web/
├── src/
│   ├── api/                 # axios 实例与接口封装
│   │   ├── http.ts
│   │   ├── review.ts
│   │   └── eval.ts
│   ├── assets/styles/main.css
│   ├── components/SourceViewer.vue   # Monaco 源码查看 + 结论行高亮 + diff 新增行高亮
│   ├── layouts/AppLayout.vue         # 顶栏导航布局
│   ├── router/index.ts
│   ├── types/review.ts               # 审查相关 TS 类型
│   ├── types/eval.ts                 # 评测相关 TS 类型
│   ├── utils/                        # 格式化、Monaco worker 配置、统一 diff 解析（diff.ts）
│   └── views/
│       ├── HomeView.vue              # 整文件上传 / 路径、增量 diff（文本/补丁/git 基线）提交、规则开关、离线回放
│       ├── HistoryView.vue           # 审查历史（状态 + 批次过滤 + diff 模式标签）
│       ├── ReviewDetailView.vue      # 摘要、运行留痕、结论、源码定位、Diff 变更、证据链、Tier B、产物
│       └── EvalView.vue              # 批量评测（创建、历史、逐样本明细、指标卡、CSV、续跑）
├── vite.config.ts           # /api 代理到 127.0.0.1:8000
├── tsconfig.json
└── .env.example
```

## 快速启动

```powershell
cd LLM-Analysis-web
npm install
npm run dev
```

浏览器访问 `http://127.0.0.1:5173`。开发服务器会将 `/api` 代理到
`http://127.0.0.1:8000`，所以需要先启动后端：

```powershell
cd ..\LLM-Analysis-server
..\code-review-mvp\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

如后端地址不同，在 `LLM-Analysis-web/.env` 中设置：

```env
VITE_API_BASE_URL=http://127.0.0.1:8000/api
```

## 构建与类型检查

```powershell
npm run type-check
npm run build
```

## 已对接的接口

| 页面 | 接口 |
| --- | --- |
| 提交审查 | `POST /api/review`（multipart `file` 或 JSON `{"path": ...}`，支持 `disabled_rule_ids`；目录展开为批次）；增量 diff 支持 `diff_text`/`diff` 文件或 `base`+`head`+`repo_root`，可选 `path` 单文件与 `diff_context_lines` |
| 离线回放 | `POST /api/review/replay`（`run_id`/`run_dir`，展示 replay 标记） |
| 审查详情 | `GET /api/review/{task_id}`、`GET /api/review/{task_id}/source`、`GET /api/review/{task_id}/artifacts/diff.json` |
| 源码查看 | 按结论行号高亮并点击打开证据溯源；diff 任务额外高亮新增行 |
| Diff 变更 | `GET /api/review/{task_id}/patch`：解析统一 diff，展示每文件 hunk、增删行与新旧行号，并在新增行上标出对应结论；点击定位源码或证据 |
| 审查历史 | `GET /api/reviews?limit=&offset=&status=&batch_id=` |
| 原始产物 | `GET /api/review/{task_id}/artifacts/{name}` |
| 批量评测 | `POST /api/eval/run`、`GET /api/eval/runs`、`GET /api/eval/{id}`、`GET /api/eval/{id}/samples`、`GET /api/eval/{id}/csv`、`POST /api/eval/{id}/resume` |

## 后续扩展点

- **状态管理**：页面增多后可引入 Pinia 管理任务轮询与用户设置。
- **认证与多用户**：当前为单机单用户 MVP。
