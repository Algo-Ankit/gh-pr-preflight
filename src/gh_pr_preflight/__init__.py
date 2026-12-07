"""Pre-flight GitHub issue & repository gate scanner."""

from .client import (
    GateSignal,
    IssueTarget,
    PreflightReport,
    VelocityMetrics,
    Verdict,
    evaluate_preflight,
    parse_issue_target,
    run_preflight,
    scan_repo_issues,
)

__all__ = [
    "GateSignal",
    "IssueTarget",
    "PreflightReport",
    "VelocityMetrics",
    "Verdict",
    "evaluate_preflight",
    "parse_issue_target",
    "run_preflight",
    "scan_repo_issues",
]
