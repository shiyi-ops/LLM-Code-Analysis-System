# OWASP 300 实验分析

- 实验日期：2026-12-15 至 2026-12-16
- 样本：OWASP Benchmark 分层抽样 300 例（161 个真实漏洞样本、139 个非漏洞样本；随机种子 20261215）
- 数据来源：`owasp-bench/expectedresults-1.2.csv` 与 `code-review-mvp/samples/owasp_sample_300.json`
- 模型：`deepseek-chat`（快照日期 2026-12-15）
- 提示词版本：主提示词 `m2-v1`；Tier B `tier-b-v1`；B2 `b2-v1`；去 verdicts 消融 `m2-v1-noverdicts`
- 证据工具链：semgrep 1.189.0，规则集 commit `42b26ef1bb1f6335270e25cc27133deb16edd416`
- 评测口径：`doc/选题一-需求规格说明书与MVP方案-v1.3.docx` §7.2；匹配（文件，行号 ±2，CWE）
- 运行方式：并发 2，各模式顺序执行；六个模式均完成 300/300、失败 0

## 1. 总体结果

汇总文件：`code-review-mvp/data/eval_runs/owasp300-comparison.md`；按类别明细：`code-review-mvp/data/eval_runs/owasp300-by-stratum.csv`。

| 模式 | 完成 | 失败 | precision | recall | f1 | line_hit_rate | raw_hallucination_rate | grounded_rate | residual_hallucination_rate | dismissal_error_rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B1（仅 Semgrep） | 300 | 0 | 0.3020 | 0.7578 | 0.4319 | N/A | 0.0000 | 1.0000 | 0.6980 | N/A |
| B2（仅 LLM） | 300 | 0 | 0.1759 | 0.8447 | 0.2912 | N/A | 0.0349 | 0.9651 | 0.8241 | N/A |
| B3（本方案） | 300 | 0 | 0.4674 | 0.7578 | 0.5782 | N/A | 0.0000 | 1.0000 | 0.5326 | 0.0278 |
| B3-NV（去 verdicts） | 300 | 0 | 0.3262 | 0.7578 | 0.4561 | N/A | 0.0000 | 1.0000 | 0.6738 | N/A |
| B3-NC34（去 C3/C4） | 300 | 0 | 0.4639 | 0.7578 | 0.5755 | N/A | 0.0000 | 1.0000 | 0.5361 | 0.0270 |
| B3-NR（去语义重试） | 300 | 0 | 0.4569 | 0.7578 | 0.5701 | N/A | 0.0059 | 1.0000 | 0.5431 | 0.0291 |

计数明细：

| 模式 | 最终结论数 | 命中缺陷数 | 缺陷总数 | raw 失败/总数 | grounded 通过/总数 | dismissed/误 dismissed |
|---|---:|---:|---:|---:|---:|---:|
| B1 | 404 | 122 | 161 | 0/404 | 404/404 | 0/0 |
| B2 | 773 | 136 | 161 | 27/773 | 746/773 | 0/0 |
| B3 | 261 | 122 | 161 | 0/665 | 665/665 | 108/3 |
| B3-NV | 374 | 122 | 161 | 0/374 | 374/374 | 0/0 |
| B3-NC34 | 263 | 122 | 161 | 0/667 | 667/667 | 111/3 |
| B3-NR | 267 | 122 | 161 | 4/675 | 671/671 | 103/3 |

说明：OWASP Benchmark 的 expected results 只给出样本级类别与 CWE、没有缺陷行号，因此 `line_hit_rate` 不可计算，记为 N/A；`grounded_rate` 在 B3 中按最终 A 级 findings 与 verdicts 统计。B1 的元数据 `raw`/`grounded` 按其“静态告警即结论”的口径计，B2 按三条非证据规则判定。

## 2. 主要结论

### 2.1 B3 相对两个基线的收益与代价

- **相对 B1（仅静态分析）**：precision 从 0.3020 提升到 0.4674（+0.1654），F1 从 0.4319 提升到 0.5782（+0.1463），recall 不变（0.7578）。B1 的 404 条告警经证据约束与模型裁决后保留 261 条列为最终结论，其中命中缺陷仍为 122 条；被过滤的主要是静态规则的误报。B3 的 recall 与 B1 相同，说明本方案并未增加 Semgrep 规则未覆盖的漏洞类型，收益主要来自对告警的证实与降噪。
- **相对 B2（仅大模型）**：precision 从 0.1759 提升到 0.4674（+0.2915），F1 从 0.2912 提升到 0.5782（+0.2870），raw_hallucination_rate 从 0.0349 降到 0.0000，residual_hallucination_rate 从 0.8241 降到 0.5326；代价是 recall 从 0.8447 降到 0.7578（−0.0869）。B2 产出 773 条结论（其中 raw 校验失败 27 条），B3 只产出 261 条；B2 召回的额外缺陷主要来自证据集未覆盖的类别与静态规则漏报，但在没有证据约束时伴随大量误报。
- 两条基线在 161 个真实漏洞样本上的 recall 分别为 0.7578（B1）与 0.8447（B2）；B3 与 B1 相同，位于两者之间但精度最高。论文可将“证据约束带来的精度—召回取舍”作为核心结果呈现。

### 2.2 消融实验

- **去 verdicts（B3-NV）**：precision 由 0.4674 降至 0.3262（−0.1412），F1 由 0.5782 降至 0.4561（−0.1221），最终结论数由 261 增至 374；recall 不变。该组去掉了 verdicts 裁决与证据引用约束，说明**证据裁决是精度提升的主要来源**，没有 verdicts 时模型更容易提出缺乏证据支撑的结论。
- **去 C3/C4（B3-NC34）**：precision 0.4639（−0.0035）、F1 0.5755（−0.0027）、recall 不变；最终结论数 263 对 261。C3/C4 在该数据集上的边际影响很小，原因与 OWASP 标注没有缺陷行号、且模型对证据行号/引用的违例本身较少有关；C3/C4 的作用在注入测试 A3 中单独验证（C3 5/5、C4 5/5）。
- **去语义重试（B3-NR）**：precision 0.4569（−0.0105）、F1 0.5701（−0.0081），raw_hallucination_rate 由 0.0000 升至 0.0059（4/675 条校验失败），grounded 统计仍为通过 671/671；recall 不变。语义重试把原本校验失败的 4 条结论修复/剔除，对整体指标影响有限但可测。
- 三个消融的 recall 均与 B3 相同（0.7578），说明在 OWASP 的样例上 B3 的召回由静态证据覆盖决定；消融主要作用于 precision、幻觉率与结论规模。

## 3. 分类别观察（真实漏洞样本）

以下取自 `owasp300-by-stratum.csv`，均为 `is_vulnerable=True` 分层，按 B3 结果概括；完整数值见该 CSV。

| 类别 | 样本数 | B3 recall | B3 precision | 主要现象 |
|---|---:|---:|---:|---|
| cmdi | 13 | 0.7692 | 0.5882 | Semgrep 有覆盖，模型过滤部分误报 |
| crypto | 14 | 0.0000 | 0.0000 | 规则集未覆盖该类别；B2 recall=1.0 但 precision=0.2745，说明证据约束的代价 |
| hash | 14 | 0.5714 | 0.3333 | 证据约束保留了较多未命中告警 |
| ldapi | 15 | 0.9333 | 1.0000 | 精度与召回均高 |
| pathtraver | 14 | 0.9286 | 0.9286 | B1 precision 0.5909 → B3 0.9286，降噪明显 |
| securecookie | 3 | 1.0000 | 1.0000 | 小样本 |
| sqli | 29 | 0.9310 | 0.9643 | B1 precision 0.6923 → B3 0.9643 |
| trustbound | 9 | 0.3333 | 1.0000 | 召回低但 outputs 均命中 |
| weakrand | 23 | 1.0000 | 0.9583 | 稳定命中 |
| xpathi | 1 | 1.0000 | 0.5000 | 单样本 |
| xss | 26 | 0.7692 | 1.0000 | B1 与 B3 精度一致，recall 受规则覆盖限制 |

在 139 个非漏洞样本上，B1/B2/B3 的结论数分别为 165、369、95；B3 把非漏洞样本上的平均结论数从 B1 的 1.19 条、B2 的 2.65 条降到 0.68 条，说明证据约束与校验层有效压低了“无中生有”的告警。在真实漏洞样本分层中，B2 的 raw 幻觉以 ldapi（7/32）、cmdi（4/28）、crypto（3/51）最高；B3 在相同分层上 raw_hallucination_rate 均为 0。

## 4. 局限与威胁

1. **OWASP 无缺陷行号**：line_hit_rate 只能记为 N/A；C3/C4 的有效性主要由 A3 注入测试与 BuggyService 自测覆盖，OWASP 上的结论以文件级/CWE 级指标为主。
2. **模型输出波动**：运行中出现个别样本因模型输出 JSON 截断或 `{"arguments": ...}` 包装导致 schema 校验失败；通过断点续跑（resume）重试后六个模式均达到 300/300。最终数字对应最后一次成功样本的结果，*run.json* 与样本 JSON 保留完整运行记录。
3. **并发环境**：曾尝试多种并发/并行方式，Semgrep 在高并发下出现 `semgrep produced no JSON (rc=2)` 等启动失败；实验统一采用单模式并发 2 顺序运行，失败重试后收敛。高并发失败属于运行环境问题，不是模型/规则结果。
4. **300 例分层样本不等于全量**：样本按类别 × 是否漏洞的比例分层，结论的外推需以 M5 的 2740 全量结果为准。
5. **B1/B2 的 raw/grounded 口径**：两者没有 C1–C4 证据校验，B1 把静态告警全部视为 raw 通过、grounded 通过，B2 用三条非证据规则替代；跨模式比较时应以 precision/recall/F1 与 residual 为主，raw/grounded 仅作各自口径内的稳定性指标。

## 5. 复现与产物

- 样本清单：`code-review-mvp/samples/owasp_sample_300.json`
- 指标定义：`doc/选题一-需求规格说明书与MVP方案-v1.3.docx` §7.2
- 汇总脚本：`code-review-mvp/scripts/summarize_owasp_experiments.py`
- 汇总/明细：`code-review-mvp/data/eval_runs/owasp300-comparison.md`、`owasp300-by-stratum.csv`、`owasp300-summary.json`
- 各模式样本级结果：`code-review-mvp/data/eval_runs/owasp300-<mode>/samples/*.json` 与 `metrics.csv`
- 汇总刷新命令：`python scripts/summarize_owasp_experiments.py`（需在 `code-review-mvp` 目录或传入绝对路径运行）
