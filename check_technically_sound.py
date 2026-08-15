#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail if experience/project bullets look soft or lack technical signal.

Usage:
  python check_technically_sound.py Candidate_Name_FrostBank_SWE_II_Java_CV.yaml
  python check_technically_sound.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

SOFT = re.compile(
    r"(?i)\b("
    r"documented|documenting|communicated clearly|communicat|"
    r"collaborat(?:ed|ion)? with|partner(?:ed)? with|"
    r"runbooks?|peer review|wrote notes|kept notes|checklist|"
    r"for teammates|for peers?|for partners|for integrators|"
    r"cross-functional|all-win|customer-driven iteration|"
    r"learning path|not an assignment|built because|"
    r"for the sake of|practis(?:e|ed) clear|clear release notes|"
    r"support the pipeline|walked a peer|open notes|"
    r"design review before|with peer review"
    r")\b"
)

TECH = re.compile(
    r"(?i)("
    r"p95|p99|p50|locust|junit|mockito|sql|explain|index|timeout|retry|"
    r"circuit|bulkhead|kafka|rabbitmq|docker|kubernetes|ci\b|schema|"
    r"idempotent|jwt|oauth|dynamodb|mysql|postgresql|mongodb|rps|"
    r"roc-auc|wiremock|resilience|dlq|upsert|ttl|select for update|"
    r"openapi|jenkins|migration|queue|lag|throttle|histogram|bootstrap|"
    r"stratified|pydantic|backoff|pytest|celery|redis|grpc|terraform|"
    r"prometheus|opensearch|parquet|cdf|clock skew|leakage|authz|"
    r"webhook|ledger|partition|pool|prefetch|health check|readiness|"
    r"constraint|configmap|networkpolic|estimator|ate\b|aws\b|fail-closed|"
    r"guarded transition|state machine|optimistic|versioning|"
    r"f1\b|ann\b|embedding|copilot|cursor|llm|rag\b|django|react|locust|"
    r"pytorch|transformer|onnx|tensorrt|cnn\b|gnn\b|mAP|idf1|minADE|bev\b|"
    r"mlir|llvm|cuda|filecheck|quantiz|occupancy|register pressure|tensor|"
    r"dialect|compiler|kernel|shared.memory|golden.vector|\bir\b|gemm|kv.cache|"
    r"c\+\+|pass dependency|analysis invalidation|\bgpu\b|\bcpu\b|"
    # Privacy / security engineering. A differential-privacy bullet is as
    # technically concrete as a p95 bullet; without these a genuinely rigorous
    # privacy project got told to "name a real mechanism (index/cache, queue)",
    # which is infrastructure vocabulary it has no honest reason to use.
    r"differential privacy|\bdp\b|laplace|gaussian noise|epsilon|privacy budget|"
    r"k-anonym|re-identification|secure aggregation|masking|federated|fedavg|"
    r"client selection|gradient|encryption|hashing|salt|rbac|acl\b|audit log|"
    r"redaction|anonymiz|anonymis|threat model|least privilege|"
    # Modelling / evaluation method.
    r"cross-validation|held-out|precision|recall|confusion matrix|calibration|"
    r"confidence interval|significance|variance|drift|psi\b|feature store|"
    r"ablation|hyperparameter|regularis|regulariz|overfit|baseline|"
    # Data engineering.
    r"materialized view|materialised view|window function|normalis|normaliz|"
    r"denormalis|denormaliz|etl\b|elt\b|batch|streaming|checkpoint|watermark|"
    r"backfill|deduplicat|cardinality|"
    # Product / frontend engineering, which product roles are actually about.
    r"typescript|component|state machine|discriminated union|memo|"
    r"server-side render|hydration|accessibility|aria\b|debounce|"
    r"optimistic update|form validation|typed api|contract test|feature flag|"
    r"telemetry|instrumentation|funnel|"
    # Concurrency and correctness.
    r"lock-free|mutex|race condition|deadlock|atomic|transaction|isolation level|"
    r"consistency|invariant|idempoten|exactly-once|at-least-once"
    r")"
)

BULLET = re.compile(r'^\s+-\s+"(.*)"\s*$')


def section_bullets(text: str) -> list[tuple[str, int, str]]:
    lines = text.splitlines()
    section = ""
    in_highlights = False
    out: list[tuple[str, int, str]] = []
    for i, line in enumerate(lines, 1):
        if re.match(r"^\s{4}(professional experience|projects):\s*$", line):
            section = line.strip().rstrip(":")
            in_highlights = False
            continue
        if re.match(r"^\s{4}(education|skills|achievements|Summary):\s*$", line):
            section = ""
            in_highlights = False
            continue
        if section and re.match(r"^\s+highlights:\s*$", line):
            in_highlights = True
            continue
        if in_highlights:
            m = BULLET.match(line)
            if m:
                out.append((section, i, m.group(1)))
            elif line.strip() and not line.strip().startswith("#"):
                if re.match(r"^\s{4,6}\w", line) and not line.strip().startswith("-"):
                    in_highlights = False
    return out


def check_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []
    for section, lineno, body in section_bullets(text):
        if SOFT.search(body):
            errors.append(f"{path.name}:{lineno}: SOFT [{section}] {body[:140]}")
            continue
        if not TECH.search(body):
            errors.append(f"{path.name}:{lineno}: WEAK_TECH [{section}] {body[:140]}")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parent
    args = sys.argv[1:]
    if args:
        paths = [Path(a) if Path(a).is_absolute() else root / a for a in args]
    else:
        paths = sorted(root.glob("Candidate_Name_*_CV.yaml"))
    all_err: list[str] = []
    for path in paths:
        if not path.exists():
            print(f"missing: {path}", file=sys.stderr)
            return 2
        errs = check_file(path)
        all_err.extend(errs)
        if not errs:
            n = len(section_bullets(path.read_text(encoding="utf-8")))
            print(f"OK {path.name} ({n} experience/project bullets)")
        else:
            print(f"FAIL {path.name} ({len(errs)} issues)")
    for e in all_err:
        print(e)
    if all_err:
        print(
            f"\n{len(all_err)} issue(s) - rewrite before deliver.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
