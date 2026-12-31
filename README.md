# LLM-Code-Analysis-System
LLM Code Analysis System Graduation Project

## 目录

- [`code-review-mvp/`](code-review-mvp/)：审查核心（Semgrep → 证据 → DeepSeek → 四道接地校验；支持整文件与增量 diff 过滤）
- [`LLM-Analysis-server/`](LLM-Analysis-server/)：后端服务框架（FastAPI + SQLite/SQLModel，封装审查核心、diff 审查接入、Tier B、评测与回放）
- [`LLM-Analysis-web/`](LLM-Analysis-web/)：前端框架（Vue 3 + Vite + TypeScript + Element Plus + Monaco；支持整文件/目录批次与增量 diff 提交、Diff 变更可视化）
- [`doc/`](doc/)：需求规格说明书与答辩材料
- [`doc/使用手册.md`](doc/使用手册.md)：从启动、网页操作、接口到命令行与排错的完整使用手册

## 本地启动

后端：

```powershell
cd LLM-Analysis-server
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

前端：

```powershell
cd LLM-Analysis-web
npm install
npm run dev
```

分别查看 [`LLM-Analysis-server/README.md`](LLM-Analysis-server/README.md) 和
[`LLM-Analysis-web/README.md`](LLM-Analysis-web/README.md) 了解接口、目录结构与扩展点。
