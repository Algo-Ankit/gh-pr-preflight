"""CLI entrypoint for gh-pr-preflight."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from .client import PreflightReport, Verdict, run_preflight, scan_repo_issues


def _resolve_token(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key)
        if val:
            return val
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return None


def _format_report(report: PreflightReport) -> str:
    vel = report.velocity
    median_str = f"{vel.median_merge_hours:.1f}h" if vel.median_merge_hours is not None else "n/a"
    lines = [
        f"[{report.verdict.value}] {report.target} — {report.title}",
        f"  URL: {report.url} (state={report.state})",
        (
            f"  Velocity (last {vel.sampled_merged_prs} merged PRs): "
            f"{vel.external_merged_prs} external ({vel.external_merge_ratio * 100:.0f}%), "
            f"median merge={median_str}"
        ),
    ]
    if report.signals:
        lines.append("  Signals:")
        for sig in report.signals:
            lines.append(f"    - [{sig.severity.value}] {sig.code}: {sig.summary}")
    else:
        lines.append("  Signals: none (clean, unclaimed, no hidden competing PRs)")
    if report.competing_prs:
        lines.append("  Competing PRs:")
        for pr in report.competing_prs:
            lines.append(
                f"    - #{pr['number']} [{pr['state']}] via {pr['source']}: {pr['url']}"
            )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gh-pr-preflight",
        description=(
            "Check GitHub issues for hidden competing PRs and repository contribution gates."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="GitHub issue URL(s) or owner/repo#number slugs.",
    )
    parser.add_argument(
        "--scan",
        metavar="OWNER/REPO",
        help="Scan recent open issues in a repository.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Number of recent open issues to inspect with --scan (default: 10).",
    )
    parser.add_argument(
        "--token",
        help="GitHub token (defaults to GITHUB_TOKEN, GH_TOKEN, or `gh auth token`).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--fail-on-skip",
        action="store_true",
        help="Exit with code 2 if any target evaluates to SKIP.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.targets and not args.scan:
        parser.error("Provide at least one issue target or --scan OWNER/REPO.")

    token = _resolve_token(args.token)
    if not token:
        print(
            "Warning: No GitHub token found. "
            "GraphQL API calls require GITHUB_TOKEN or `gh auth login`.",
            file=sys.stderr,
        )

    reports: list[PreflightReport] = []
    if args.scan:
        reports.extend(scan_repo_issues(args.scan, limit=args.limit, token=token))
    for target in args.targets:
        reports.append(run_preflight(target, token=token))

    if args.as_json:
        print(json.dumps([r.to_dict() for r in reports], indent=2))
    else:
        print("\n\n".join(_format_report(r) for r in reports))

    if args.fail_on_skip and any(r.verdict == Verdict.SKIP for r in reports):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
