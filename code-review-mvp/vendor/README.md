# vendor/semgrep-rules — 规则集离线副本

本目录是 [semgrep/semgrep-rules](https://github.com/semgrep/semgrep-rules) 的**稀疏浅克隆副本**，只保留 `java/` 子目录。内嵌 `.git` 已移除，规则文件以普通文件随主仓库提交，用于满足：

- NFR-03：规则集 vendored 并记录 commit，保证不同时间跑出的指标可比；
- A1 / A6：断网或 registry 不可用时仍能完成扫描，且证据与规则 ID 可复现。

## 记录

| 项 | 值 |
|---|---|
| 上游仓库 | https://github.com/semgrep/semgrep-rules |
| commit | `42b26ef1bb1f6335270e25cc27133deb16edd416` |
| 克隆日期 | 2026-12-14 |
| 稀疏范围 | `java/`（125 个规则文件，加载 134 条规则，实际执行 117 条） |
| 克隆方式 | `git clone --depth 1 --filter=blob:none --sparse` + `git sparse-checkout set java` |

本目录不再保留 `.git`，上游 commit 以上表记录为准；需要核对时，可在临时目录按相同方式稀疏克隆到该 commit，再与 `java/` 目录比对。

## 用法

```bash
# 离线 / 可复现（推荐，MVP 默认）
semgrep --config vendor/semgrep-rules/java --config rules/demo.yaml --json samples/BuggyService.java

# 在线 registry（对照用，规则数不同：p/java 为 60 条）
semgrep --config p/java --config rules/demo.yaml --json samples/BuggyService.java
```

对 `samples/BuggyService.java` 两者结果一致：6 条 finding（D1/D2/D3/D4/D6/D7），D5 不覆盖。

## 规则 ID 归一化（重要）

以本地路径传 `--config` 时，semgrep 生成的 `check_id` 会带上配置路径前缀：

```
vendor.semgrep-rules.java.lang.security.audit.formatted-sql-string
```

而在线 `p/java` 生成的是 `java.lang.security.audit.formatted-sql-string`。两者混用会让同一缺陷在证据库里出现两个规则 ID，破坏 A6 的「同规则 commit 逐字节一致」。因此 `app/scanner.py` 落库前必须去掉 `vendor.semgrep-rules.` 前缀再写 `Evidence.rule_id`。

## 更新规则集

在仓库外的临时目录稀疏克隆上游，检出目标 commit，把新的 `java/` 覆盖到本目录（不要带回临时目录的 `.git`），再把新 commit 与日期写回本文件与报告元数据。

更新后必须重跑基准样本与指标脚本，并更新 `doc/选题一-需求规格说明书与MVP方案.docx` §4.4 的实测说明。
