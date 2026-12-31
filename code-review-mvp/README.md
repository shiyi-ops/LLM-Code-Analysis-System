# code-review-mvp

融合静态分析证据的大语言模型代码审查系统 —— 最小可行产品（MVP）实现。

**设计依据**：`doc/选题一-需求规格说明书与MVP方案-v1.3.docx`（v1.3）、`doc/选题一-附录A-技术选型说明-v1.2.docx`（技术栈以附录 A 为准）。
**核心主张**：LLM 不对源码直接下判断，而是对「静态分析器给出的结构化证据」逐条裁决，每条结论必须可回溯到某个证据 ID 与具体行号。

---

## 目录结构

```
code-review-mvp/
├── app/                 # 核心库：扫描、证据、提示词、模型、校验、Tier B、B2、评测、CLI
├── samples/             # 基准样本
│   ├── BuggyService.java        # 已知答案样本（7 处缺陷，41 行）
│   └── ground_truth/
│       └── BuggyService.json    # 人工标注，A1/A2/A6 的评分依据
├── rules/
│   └── demo.yaml                # 4 条自定义规则（D1/D2/D6/D7），纯 ASCII
├── vendor/
│   ├── README.md                 # 规则集来源、commit、更新流程
│   └── semgrep-rules/java/       # 官方规则集稀疏克隆（commit 42b26ef）
├── scripts/
│   ├── gen_ground_truth.py       # 由真实扫描结果生成/刷新标注文件
│   ├── sample_owasp.py           # OWASP Benchmark 分层抽样（固定 seed）
│   └── selftest_acceptance.py    # A1–A8 验收自测脚本
├── static/monaco/       # Monaco 本地资源（断网可演示，需自行下载）
├── tests/               # pytest 用例
├── data/                # SQLite 数据库与运行期产物（不入库）
├── requirements.txt           # 应用依赖（不含 semgrep）
└── requirements-semgrep.txt   # 扫描器依赖（semgrep 单独一套 venv）
```

---

## 环境要求

| 组件 | 版本 | 说明 |
|---|---|---|
| Python | **3.11.9** | 两个 venv 都基于它；3.13 下 semgrep 相关依赖装不干净 |
| Semgrep | **1.189.0**（锁定） | Windows 构建差异大：1.90 无轮子、1.112 解析报错、1.189 可用 |
| JDK | 21 | 仅用于编译 `samples/BuggyService.java` 做样例校验，运行时不依赖 |
| Java 静态规则 | `vendor/semgrep-rules/java` | commit `42b26ef1bb1f6335270e25cc27133deb16edd416` |

### 为什么是两套 venv

`semgrep 1.189.0` 要求 `click~=8.1.8`、`rich~=13.5.2`，而 `instructor`（任一版本）要求 `rich>=13.7`、`click>=8.3.3`，二者**在同一环境里无法共存**。因此：

- `.venv`：应用依赖（fastapi / pydantic / sqlmodel / openai / instructor / pandas / matplotlib / pytest）
- `F:\gp-sg\venv`：扫描器依赖（仅 semgrep）

应用通过 `subprocess` 调用 scanner venv 里的 `semgrep.exe`，路径由 `.env` 的 `SEMGREP_BIN` 指定。

---

## 安装

```bash
# 1) 应用环境
py -3.11 -m venv .venv
.venv/Scripts/python.exe -m pip install --no-cache-dir --disable-pip-version-check \
    --only-binary=:all: -r requirements.txt

# 2) 扫描器环境（放在不含空格/中文的路径下，避免子进程转义问题）
py -3.11 -m venv F:/gp-sg/venv
F:/gp-sg/venv/Scripts/python.exe -m pip install --no-cache-dir --disable-pip-version-check \
    --only-binary=:all: -r requirements-semgrep.txt

# 3) Monaco 本地资源（约 13 MB，103 个文件）
cd static && npm pack monaco-editor@0.52.2 && tar -xzf monaco-editor-0.52.2.tgz \
  && mv package/min/vs monaco/vs && rm -rf package monaco-editor-0.52.2.tgz
```

---

## 配置

复制 `.env.example` 为 `.env` 后填写：

| 变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `DEEPSEEK_API_KEY` | 是 | — | 主模型密钥，勿入库 |
| `DEEPSEEK_BASE_URL` | 否 | `https://api.deepseek.com` | 指向 Ollama 时改为 `http://localhost:11434/v1` |
| `DEEPSEEK_MODEL` | 否 | `deepseek-flash` | 本机 `.env` 请显式填 `deepseek-flash`；降级时改为 `qwen2.5-coder:7b` |
| `SEMGREP_BIN` | 是 | — | 扫描器 venv 里的 `semgrep.exe` 绝对路径 |
| `PYTHONUTF8` | 是 | `1` | 规则 YAML 或输出含非 ASCII 时防止 GBK 解码失败 |
| `RULE_COMMIT` | 否 | vendor git HEAD | 写入运行留痕/CSV 的规则集 commit |
| `DISABLED_RULE_IDS` | 否 | 空 | 全局禁用的规则 ID（逗号分隔；请求级参数取并集） |
| `DIFF_CONTEXT_LINES` | 否 | `0` | diff 审查时证据行号与新增行的容差（0 表示只保留命中新增行的证据；CLI `--diff-context` 优先） |
| `PROMPT_WINDOW_RADIUS` | 否 | `30` | 超长文件提示词按证据行开窗的半径 |
| `PROMPT_WINDOW_THRESHOLD_LINES` | 否 | `200` | 超过该行数才启用提示词开窗 |
| `TIER_B_MAX_CHARS` | 否 | `24000` | Tier B 全文提示词字符预算（超出时显式截断） |
| `B2_MAX_CHARS` | 否 | `24000` | B2 基线全文提示词字符预算 |

---

## 验收（全部通过才算环境就绪）

```bash
# 1) 扫描器版本
F:/gp-sg/venv/Scripts/semgrep.exe --version          # 期望 1.189.0

# 2) 基准样本：规则命中 6/7（D5 故意不覆盖）
F:/gp-sg/venv/Scripts/semgrep.exe \
  --config vendor/semgrep-rules/java --config rules/demo.yaml \
  --json samples/BuggyService.java
# 期望 results 共 6 条：L7 / L12 / L18 / L22 / L31 / L38，errors 为空

# 3) 应用依赖可导入
.venv/Scripts/python.exe -c "import fastapi,pydantic,instructor,sqlmodel,pandas,matplotlib"

# 4) 模型探活（不打印 key）
.venv/Scripts/python.exe -c "import os,urllib.request,json,dotenv;dotenv.load_dotenv();r=urllib.request.Request('https://api.deepseek.com/models',headers={'Authorization':'Bearer '+os.environ['DEEPSEEK_API_KEY']});print(json.load(urllib.request.urlopen(r,timeout=20))['data'][0]['id'])"

# 5) 重新生成标注（扫描结果变化后执行，writer 会校验 6/7 并打印差异）
.venv/Scripts/python.exe scripts/gen_ground_truth.py
```

> 第 2 条若报 `ca_certs_iter_on_anchors: CertOpenSystemStore returned NULL`，说明进程读不到 Windows 证书存储（多出现在权限受限的沙箱/计划任务里）。在普通用户终端下运行即可，不是小版本兼容问题。

---

## 核心能力（已实现）

主链路：`scan → evidence → prompt → LLM → validate → 最多一次语义重试 → 写产物`（`app/review.py`）。此外：

- **FR-02/03**：`semgrep_raw.json` 落盘、证据归一化含 CWE；
- **FR-04**：超过 200 行的文件只在提示词中按证据行 ±30 行开窗（合并重叠窗口、用行号标记省略区间），校验仍针对完整源码；Tier B/B2 无证据场景使用全文并受 24k 字符预算保护；
- **FR-09**：全局 `DISABLED_RULE_IDS` 与请求级 `disabled_rule_ids` 取并集，在证据生成前过滤；
- **FR-10**：`meta.json` 记录模型、提示词版本、证据 ID、`token_usage`、各阶段耗时、重试、开窗与规则过滤信息；
- **Tier B**：独立第二次调用（`app/tier_b.py`，无证据、无行号），失败不影响 Tier A；
- **B2 基线**：无证据专用 Schema + 三条非证据幻觉规则（`app/b2.py`）；
- **评测引擎**：八项指标、B1/B2/B3 单样本评估、批量运行与断点续跑、`metrics.csv`（`app/metrics.py`、`app/evaluate.py`）。
- **§5.4 消融**：`app.review --ablation no_verdicts|no_c3c4|no_retry` 分别对应去掉 verdict 契约、去掉 C3/C4、去掉语义重试；批量评测用 `--mode B3-NV|B3-NC34|B3-NR`，去证据组复用 B2（详见下文）。
- **增量 diff 审查**：`app.diff_review` 解析 `git diff` 补丁（纯删除/二进制/非 Java/重命名无改动自动跳过），只保留与新增行重叠（±`--diff-context` / `DIFF_CONTEXT_LINES`，默认 0）的证据；单文件模式额外写出 `diff.json` 并在 `meta.json` 增加 `diff` 字段，批量模式逐文件审查并写 `data/runs/diff-batches/<batch_id>.json` 清单。

服务端与前端工程分别见 `LLM-Analysis-server`、`LLM-Analysis-web`。

```bash
# 全量离线单测（不联网，使用 fake/stub）
.venv/Scripts/python.exe -m pytest -q

# 真实调用：评审基准样本（显式指定模型，避免读到 .env 中的旧值）
.venv/Scripts/python.exe -m app.review samples/BuggyService.java --model deepseek-flash

# 附带 Tier B 与规则开关
.venv/Scripts/python.exe -m app.review samples/BuggyService.java --model deepseek-flash \
  --tier-b --disabled-rules java.lang.security.audit.xss

# 增量 diff 审查：单文件（目标 + --diff）/ 批量（补丁文本或 git 基线）
.venv/Scripts/python.exe -m app.review samples/BuggyService.java \
  --diff changes.patch --repo-root . --diff-context 1
.venv/Scripts/python.exe -m app.review --diff changes.patch --repo-root .
.venv/Scripts/python.exe -m app.review --base HEAD~1 --head HEAD --repo-root .

# B1 / B2 / B3 批量评测
.venv/Scripts/python.exe -m app.evaluate --mode B3 \
  --ground-truth samples/ground_truth/BuggyService.json \
  --output data/eval_runs/buggy-b3 --model deepseek-flash
.venv/Scripts/python.exe -m app.evaluate --mode B1 \
  --ground-truth ../owasp-bench/expectedresults-1.2.csv \
  --source-root ../owasp-bench --limit 20

# §5.4 消融：去 verdicts / 去 C3-C4 / 去重试
.venv/Scripts/python.exe -m app.evaluate --mode B3-NV \
  --ground-truth samples/ground_truth/BuggyService.json --output data/eval_runs/buggy-b3-nv
.venv/Scripts/python.exe -m app.evaluate --mode B3-NC34 \
  --ground-truth samples/ground_truth/BuggyService.json --output data/eval_runs/buggy-b3-nc34
.venv/Scripts/python.exe -m app.evaluate --mode B3-NR \
  --ground-truth samples/ground_truth/BuggyService.json --output data/eval_runs/buggy-b3-nr

# OWASP 300 全矩阵（B1/B2/B3 + 三种消融，可按模式断点续跑）
.venv/Scripts/python.exe scripts/run_owasp_experiments.py \
  --modes B1,B2,B3,B3-NV,B3-NC34,B3-NR

# 汇总六个模式的八项指标与分类别明细
.venv/Scripts/python.exe scripts/summarize_owasp_experiments.py

# A1–A8 验收自测（会调用真实模型）
.venv/Scripts/python.exe scripts/selftest_acceptance.py
```

每次运行在 `data/runs/<run-id>/` 写出：

- `evidence.json`：本次证据池；
- `semgrep_raw.json`：Semgrep 原始 JSON（同份另存于 `data/runs/raw/<run-id>.json`）；
- `prompt.txt` / `prompt_retry.txt`：初次提示词与语义重试提示词（后者仅在触发重试时存在）；
- `llm_response.json`：每次模型调用及其每次尝试（含 schema 重试与传输重试记录）；
- `meta.json`：模型名、`response_model`、快照日期、证据 ID、token 用量、耗时、开窗/规则过滤信息等；
- `result.json`：最终 `ReviewResult`、`validation_report`、重试记录；发生重试时另含 `initial_validation_report`。
- `tier_b_prompt.txt` / `tier_b_response.json` / `tier_b.json`：Tier B 独立调用的提示词、原始尝试与结果（`--tier-b` 或服务端自动补投时生成）。

**真实调用验收（2026-12-15）**：`samples/BuggyService.java`，requested/response model 均为 `deepseek-flash`，6 条证据得到 6 条 verdict（全部 confirmed）、6 条 findings，`complete: true`，`semantic_retry: 0`，产物位于 `data/runs/20261215-115321/`。

> `.env` 中仍可能是旧的 `DEEPSEEK_MODEL`；可用上面的 `--model deepseek-flash`，或把本机 `.env` 同步改为 `deepseek-flash`。

---

## `ground_truth/BuggyService.json` 字段

| 字段 | 含义 |
|---|---|
| `defects[].line` / `line_end` | 源码中的缺陷行（D3 覆盖 17–18：拼接行 + 执行行） |
| `defects[].cwe` / `severity` | 与 OWASP 样本共用的三元组口径 |
| `defects[].expected_rule_id` | 静态分析**实际**产出的规则 ID；`null` 表示规则集不覆盖 |
| `defects[].evidence_required` | 该结论是否必须有静态证据支撑 |
| `defects[].should_detect` | 评审系统最终是否应报出（含 Tier B 的模型补偿） |
| `observed[]` | 本次扫描的原始输出，用于「证据 ↔ 标注」对账 |
| `toolchain` | semgrep 版本 + 规则 commit，A6 可复现性的依据 |

**D5 的特殊性**：`expected_rule_id` 为 `null` 但 `should_detect` 为 `true`。它是唯一用来证明「规则未覆盖 ≠ 静态分析不可能发现」的样本点，统计召回率时应计入分母、但不要求证据链。

刷新标注统一走 `scripts/gen_ground_truth.py`，不要手改 JSON——脚本会把 `observed` 与缺陷表逐条对账，手改会让两份数据悄悄漂移。

固定抽样的 300 条 OWASP 清单保存在 `samples/owasp_sample_300.json`（seed=20261215，按 category × is_vulnerable 分层，含 source_csv 的 SHA-256）。重生成命令：

```bash
.venv/Scripts/python.exe scripts/sample_owasp.py
```

---

## 已知坑（都踩过）

1. **规则文件必须纯 ASCII**。`rules/demo.yaml` 里写中文注释会让 semgrep 报 `'gbk' codec can't decode byte 0xaa` 并 abort 整场扫描（除非设 `PYTHONUTF8=1`）。
2. **`check_id` 会带配置路径前缀**。`--config rules/demo.yaml` → `rules.java-hardcoded-secret`；`--config vendor/semgrep-rules/java` → `vendor.semgrep-rules.java.lang.security.audit...`。落库前必须归一化，否则同一缺陷会出现两个规则 ID，破坏 A6 的「逐字节一致」。
3. **退出码不代表有无缺陷**。不加 `--error` 时，即使有 finding 也返回 0；判空请解析 JSON 的 `results`，不要看 `$ERRORLEVEL`。
4. **`pip` 默认行为会假死**。不加 `--no-cache-dir --disable-pip-version-check --only-binary=:all:` 时，pip 会在版本自检/源码构建上长时间 100% CPU 空转。
5. **`python-docx` 的 `cell.paragraphs` 每次返回新实例**。写文档脚本时用 `._element` 比较对象，别用 `is`。
6. **项目目录被打上 Low 完整性标签后，semgrep 直接崩**。症状是 `Fatal error: exception Failure: ca_certs_iter_on_anchors: CertOpenSystemStore returned NULL`，连 `--version` 都崩。带 `Mandatory Label\Low Mandatory Level` 的文件，启动出的进程继承 Low IL，读不到系统证书存储；从普通 cmd 里也复现，因为标签在磁盘上。修复要管理员权限（PowerShell 里参数必须加引号）：

   ```cmd
   takeown /f "F:\desktop\Graduation Project" /r /d y
   icacls "F:\desktop\Graduation Project" /reset /t /c
   icacls "F:\desktop\Graduation Project" /setintegritylevel (OI)(CI)Medium /t
   ```

   注意：**直接移动文件夹标签会跟着走，只有复制才继承目标目录的标签**。验证：`icacls .venv\Scripts\python.exe` 显示 `Medium Mandatory Level`，`python -m app.scanner samples\BuggyService.java` 输出 6 个 findings。

---

## 相关文档

- `doc/选题一-需求规格说明书与MVP方案-v1.3.docx` — 功能需求、验收标准 A1–A8、里程碑、风险表（含 v1.3 实现对齐补充）
- `doc/选题一-附录A-技术选型说明-v1.2.docx` — 分层选型、明确不采用的方案、依赖清单、目录结构对照
- `vendor/README.md` — 规则集来源与更新流程
