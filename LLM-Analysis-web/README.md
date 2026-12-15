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
│   ├── components/SourceViewer.vue   # Monaco 源码查看 + 行高亮
│   ├── layouts/AppLayout.vue         # 顶栏导航布局
│   ├── router/index.ts
│   ├── types/review.ts               # 审查相关 TS 类型
│   ├── types/eval.ts                 # 评测相关 TS 类型
│   ├── utils/                        # 格式化、Monaco worker 配置
│   └── views/
│       ├── HomeView.vue              # 上传 / 路径（含目录批次）提交审查、规则开关、离线回放
│       ├── HistoryView.vue           # 审查历史（状态 + 批次过滤）
│       ├── ReviewDetailView.vue      # 摘要、运行留痕、结论、源码定位、证据链、Tier B、产物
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
| 提交审查 | `POST /api/review`（multipart `file` 或 JSON `{"path": ...}`，支持 `disabled_rule_ids`；目录展开为批次） |
| 离线回放 | `POST /api/review/replay`（`run_id`/`run_dir`，展示 replay 标记） |
| 审查详情 | `GET /api/review/{task_id}`、`GET /api/review/{task_id}/source` |
| 源码查看 | 提交成功后从详情读取源码，在 Monaco 中按结论行号高亮并点击打开证据溯源 |
| 审查历史 | `GET /api/reviews?limit=&offset=&status=&batch_id=` |
| 原始产物 | `GET /api/review/{task_id}/artifacts/{name}` |
| 批量评测 | `POST /api/eval/run`、`GET /api/eval/runs`、`GET /api/eval/{id}`、`GET /api/eval/{id}/samples`、`GET /api/eval/{id}/csv`、`POST /api/eval/{id}/resume` |

## 后续扩展点

- **状态管理**：页面增多后可引入 Pinia 管理任务轮询与用户设置。
- **认证与多用户**：当前为单机单用户 MVP。
