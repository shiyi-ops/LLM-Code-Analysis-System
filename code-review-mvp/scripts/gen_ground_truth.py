"""Generate samples/ground_truth/BuggyService.json.

Ground truth is derived from the *canonical defect table* in the requirements
doc (section 4.4), while the rule ids / observed lines come from a real semgrep
run, so the two can never drift apart silently.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "samples" / "BuggyService.java"
OUT = ROOT / "samples" / "ground_truth" / "BuggyService.json"
SEMGREP = pathlib.Path(r"F:\gp-sg\venv\Scripts\semgrep.exe")
VENDOR_RULES_COMMIT = "42b26ef1bb1f6335270e25cc27133deb16edd416"

# Canonical defect table == requirements doc, section 4.4 (D1..D7).
DEFECTS = [
    dict(id="D1", line=7,  line_end=7,  cwe="CWE-798",  severity="high",
         title="硬编码数据库口令", evidence_required=True, should_detect=True,
         note="规则证据 + 严重级别映射的验证点"),
    dict(id="D2", line=13, line_end=13, cwe="CWE-390",  severity="medium",
         title="空 catch 块吞掉异常", evidence_required=True, should_detect=True,
         note="有证据但模型需要解释才会报的典型场景"),
    dict(id="D3", line=17, line_end=18, cwe="CWE-89",   severity="critical",
         title="SQL 字符串拼接（注入）", evidence_required=True, should_detect=True,
         note="核心场景，贯穿全链路演示；规则通常报在 executeQuery 行（18）"),
    # CWE values must match the Semgrep rule metadata actually emitted for
    # the defect (D4 use-of-md5 -> CWE-328, D6 system-out -> CWE-532).
    dict(id="D4", line=22, line_end=22, cwe="CWE-328",  severity="high",
         title="使用 MD5 弱哈希算法", evidence_required=True, should_detect=True,
         note="规则 ID 到修复建议的映射验证点"),
    dict(id="D5", line=27, line_end=27, cwe="CWE-369",  severity="medium",
         title="整数除法未校验除数为零", evidence_required=False, should_detect=True,
         note="故意不写规则：验证 Tier B 在没有静态证据时能否报出；"
              "「规则未覆盖」不等于「不可发现」"),
    dict(id="D6", line=31, line_end=31, cwe="CWE-532",  severity="low",
         title="使用 System.out 输出", evidence_required=True, should_detect=True,
         note="自定义规则加载的验证点；严重级别低，不应占据报告头部"),
    dict(id="D7", line=38, line_end=38, cwe="CWE-209",  severity="low",
         title="printStackTrace 泄露调用栈", evidence_required=True, should_detect=True,
         note="同文件多缺陷聚合与排序的验证点"),
]


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=300)


def main() -> int:
    if not SAMPLE.exists():
        print(f"missing sample: {SAMPLE}", file=sys.stderr)
        return 1

    version = run([str(SEMGREP), "--version"]).stdout.strip()

    proc = run([str(SEMGREP), "--config", "vendor/semgrep-rules/java",
                "--config", "rules/demo.yaml", "--json", "--quiet", str(SAMPLE)])
    data = json.loads(proc.stdout)
    errors = data.get("errors") or []
    if errors:
        print("semgrep errors:", json.dumps(errors, ensure_ascii=False)[:800], file=sys.stderr)
        return 1

    commit = os.environ.get("RULE_COMMIT", "").strip()
    if not commit:
        if (ROOT / "vendor" / "semgrep-rules" / ".git").exists():
            try:
                commit = run(["git", "-C", "vendor/semgrep-rules", "rev-parse", "HEAD"]).stdout.strip()
            except Exception:  # noqa: BLE001 - commit is metadata, not correctness-critical
                commit = ""
        commit = commit or VENDOR_RULES_COMMIT

    observed = []
    for r in data.get("results", []):
        observed.append(dict(
            rule_id=r["check_id"],
            path=pathlib.Path(r["path"]).name,
            start_line=r["start"]["line"],
            end_line=r["end"]["line"],
            message=r["extra"]["message"].strip().splitlines()[0][:160],
        ))
    observed.sort(key=lambda x: (x["start_line"], x["rule_id"]))

    # Match each defect to at most one observed finding (same line window, +-2 tolerance).
    defects = []
    for d in DEFECTS:
        hit = next((o for o in observed
                    if abs(o["start_line"] - d["line"]) <= 2
                    and not any(x.get("rule_id") == o["rule_id"] and x["defect"] == d["id"]
                                for x in defects)), None)
        defects.append({**d, "expected_rule_id": hit["rule_id"] if hit else None})

    expected_rule_ids = {x["expected_rule_id"] for x in defects if x["expected_rule_id"]}
    extra_rules = [o for o in observed if o["rule_id"] not in expected_rule_ids]

    sample_sha = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
    doc = {
        "schema_version": "1.0",
        "sample": "samples/BuggyService.java",
        "sample_sha256": sample_sha,
        "sample_lines": len(SAMPLE.read_text(encoding="utf-8").splitlines()),
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "toolchain": {
            "semgrep": version,
            "rules_commit": commit,
            "rulesets": ["vendor/semgrep-rules/java", "rules/demo.yaml"],
        },
        "matching_policy": {
            "triple": ["line", "cwe", "severity"],
            "line_tolerance": 2,
            "note": "与 OWASP 样本共用三元组匹配口径；行号容差 +2 对应 C3 的「行号漂移」容错。",
        },
        "defects": defects,
        "observed": observed,
        "unexpected_findings": extra_rules,
        "summary": {
            "defects_total": len(defects),
            "detected_by_static": sum(1 for d in defects if d["expected_rule_id"]),
            "require_evidence": sum(1 for d in defects if d["evidence_required"]),
            "uncovered_by_rules": [d["id"] for d in defects if not d["expected_rule_id"]],
        },
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    print("semgrep", version, "| rules commit", commit[:12])
    print(f"observed={len(observed)} matched={doc['summary']['detected_by_static']}/{len(defects)} "
          f"uncovered={doc['summary']['uncovered_by_rules']} unexpected={len(extra_rules)}")
    for o in observed:
        print(f"  L{o['start_line']:<3} {o['rule_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
