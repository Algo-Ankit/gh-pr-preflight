"""GitHub GraphQL + REST client and pre-flight verdict evaluator."""

from __future__ import annotations

import re
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

import httpx

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
GITHUB_REST_URL = "https://api.github.com"

_ISSUE_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/issues/(?P<number>\d+)(?:[/?#].*)?$"
)
_ISSUE_SLUG_RE = re.compile(
    r"^(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)#(?P<number>\d+)$"
)
_PR_LINK_COMMENT_RE = re.compile(
    r"(?:/pull/|PR\s+#|pull request\s+#)(?P<num>\d+)", re.IGNORECASE
)
_FORK_COMPARE_RE = re.compile(r"github\.com/[^/]+/[^/]+/compare/", re.IGNORECASE)
_EXTERNAL_ASSOCIATIONS = frozenset(
    {"NONE", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "CONTRIBUTOR"}
)

ISSUE_PREFLIGHT_QUERY = """
query IssuePreflight($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner
    forkingAllowed
    isArchived
    contributing: object(expression: "HEAD:CONTRIBUTING.md") {
      ... on Blob {
        text
      }
    }
    githubContributing: object(expression: "HEAD:.github/CONTRIBUTING.md") {
      ... on Blob {
        text
      }
    }
    issue(number: $number) {
      number
      title
      state
      url
      assignees(first: 10) {
        nodes {
          login
        }
      }
      labels(first: 30) {
        nodes {
          name
        }
      }
      closedByPullRequestsReferences(first: 15, includeClosedPrs: true) {
        nodes {
          number
          title
          state
          url
          author {
            login
          }
        }
      }
      timelineItems(first: 25, itemTypes: [CROSS_REFERENCED_EVENT]) {
        nodes {
          ... on CrossReferencedEvent {
            willCloseTarget
            source {
              __typename
              ... on PullRequest {
                number
                title
                state
                url
                repository {
                  nameWithOwner
                }
                author {
                  login
                }
              }
            }
          }
        }
      }
      comments(last: 20) {
        nodes {
          body
          author {
            login
          }
        }
      }
    }
    pullRequests(
      states: MERGED
      last: 20
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      nodes {
        number
        createdAt
        mergedAt
        authorAssociation
      }
    }
  }
}
"""

REPO_OPEN_ISSUES_QUERY = """
query RepoOpenIssues($owner: String!, $repo: String!, $limit: Int!) {
  repository(owner: $owner, name: $repo) {
    issueNumbers: issues(
      states: OPEN
      first: $limit
      orderBy: { field: CREATED_AT, direction: DESC }
    ) {
      nodes {
        number
      }
    }
  }
}
"""


class Verdict(StrEnum):
    GO = "GO"
    CAUTION = "CAUTION"
    SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class IssueTarget:
    owner: str
    repo: str
    number: int

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass(frozen=True, slots=True)
class GateSignal:
    code: str
    severity: Verdict
    summary: str


@dataclass(frozen=True, slots=True)
class VelocityMetrics:
    sampled_merged_prs: int
    external_merged_prs: int
    external_merge_ratio: float
    median_merge_hours: float | None


@dataclass(frozen=True, slots=True)
class PreflightReport:
    target: str
    title: str
    url: str
    state: str
    verdict: Verdict
    signals: list[GateSignal]
    competing_prs: list[dict[str, Any]]
    velocity: VelocityMetrics

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "title": self.title,
            "url": self.url,
            "state": self.state,
            "verdict": self.verdict.value,
            "signals": [
                {"code": s.code, "severity": s.severity.value, "summary": s.summary}
                for s in self.signals
            ],
            "competing_prs": self.competing_prs,
            "velocity": asdict(self.velocity),
        }


def parse_issue_target(raw: str) -> IssueTarget:
    """Parse `owner/repo#123` or a GitHub issue URL into an IssueTarget."""
    cleaned = raw.strip()
    match = _ISSUE_URL_RE.match(cleaned) or _ISSUE_SLUG_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"Invalid GitHub issue target '{raw}'. Expected 'owner/repo#123' or a GitHub issue URL."
        )
    return IssueTarget(
        owner=match.group("owner"),
        repo=match.group("repo"),
        number=int(match.group("number")),
    )


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def compute_velocity(pr_nodes: list[dict[str, Any]]) -> VelocityMetrics:
    """Summarize external merge ratio and median time-to-merge across recent merged PRs."""
    if not pr_nodes:
        return VelocityMetrics(
            sampled_merged_prs=0,
            external_merged_prs=0,
            external_merge_ratio=0.0,
            median_merge_hours=None,
        )

    external_count = 0
    merge_hours: list[float] = []
    for pr in pr_nodes:
        assoc = str(pr.get("authorAssociation") or "")
        if assoc in _EXTERNAL_ASSOCIATIONS:
            external_count += 1
        created = pr.get("createdAt")
        merged = pr.get("mergedAt")
        if isinstance(created, str) and isinstance(merged, str):
            delta_h = (_parse_iso(merged) - _parse_iso(created)).total_seconds() / 3600.0
            if delta_h >= 0:
                merge_hours.append(delta_h)

    total = len(pr_nodes)
    median_h = round(statistics.median(merge_hours), 2) if merge_hours else None
    return VelocityMetrics(
        sampled_merged_prs=total,
        external_merged_prs=external_count,
        external_merge_ratio=round(external_count / total, 3),
        median_merge_hours=median_h,
    )


def _extract_contributing_text(repo_data: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("contributing", "githubContributing"):
        obj = repo_data.get(key)
        if isinstance(obj, dict) and isinstance(obj.get("text"), str):
            parts.append(obj["text"])
    return "\n".join(parts)


def evaluate_preflight(
    repo_data: dict[str, Any],
    search_prs: list[dict[str, Any]] | None = None,
) -> PreflightReport:
    """Evaluate GraphQL repository/issue payload + optional REST search PRs into a verdict."""
    repo_name = str(repo_data.get("nameWithOwner") or "")
    issue = repo_data.get("issue")
    if not isinstance(issue, dict):
        raise ValueError(f"Issue not found in repository '{repo_name}'.")

    number = int(issue["number"])
    title = str(issue.get("title") or "")
    state = str(issue.get("state") or "UNKNOWN")
    url = str(issue.get("url") or "")
    target = f"{repo_name}#{number}"

    signals: list[GateSignal] = []
    competing: dict[int, dict[str, Any]] = {}

    if repo_data.get("isArchived"):
        signals.append(GateSignal("ARCHIVED_REPO", Verdict.SKIP, "Repository is archived."))
    if repo_data.get("forkingAllowed") is False:
        signals.append(
            GateSignal("FORKING_DISABLED", Verdict.SKIP, "Repository disables forking.")
        )
    if state != "OPEN":
        signals.append(
            GateSignal("ISSUE_CLOSED", Verdict.SKIP, f"Issue state is {state}, not OPEN.")
        )

    # 1. Hidden competing PRs via closedByPullRequestsReferences
    linked_nodes = (issue.get("closedByPullRequestsReferences") or {}).get("nodes") or []
    for pr in linked_nodes:
        if not isinstance(pr, dict):
            continue
        pr_state = str(pr.get("state") or "")
        if pr_state in {"OPEN", "MERGED"}:
            pr_num = int(pr["number"])
            competing[pr_num] = {
                "number": pr_num,
                "state": pr_state,
                "title": pr.get("title", ""),
                "url": pr.get("url", ""),
                "source": "closedByPullRequestsReferences",
            }

    # 2. Timeline cross-referenced PRs in the same repo
    timeline_nodes = (issue.get("timelineItems") or {}).get("nodes") or []
    for item in timeline_nodes:
        if not isinstance(item, dict):
            continue
        src = item.get("source")
        if not isinstance(src, dict) or src.get("__typename") != "PullRequest":
            continue
        src_repo = ((src.get("repository") or {}).get("nameWithOwner")) or ""
        pr_state = str(src.get("state") or "")
        if src_repo == repo_name and pr_state == "OPEN":
            pr_num = int(src["number"])
            competing.setdefault(
                pr_num,
                {
                    "number": pr_num,
                    "state": pr_state,
                    "title": src.get("title", ""),
                    "url": src.get("url", ""),
                    "source": "timelineCrossReference",
                },
            )

    # 3. REST PR search hits mentioning #<number>
    for pr in search_prs or []:
        pr_num = pr.get("number")
        pr_state = str(pr.get("state") or "").upper()
        if isinstance(pr_num, int) and pr_state == "OPEN":
            competing.setdefault(
                pr_num,
                {
                    "number": pr_num,
                    "state": "OPEN",
                    "title": pr.get("title", ""),
                    "url": pr.get("html_url", ""),
                    "source": "restSearch",
                },
            )

    if competing:
        pr_labels = ", ".join(f"#{n} ({p['state']})" for n, p in sorted(competing.items()))
        signals.append(
            GateSignal(
                "COMPETING_PR",
                Verdict.SKIP,
                f"Competing PR(s) already linked/open: {pr_labels}.",
            )
        )

    # 4. Labels & Assignees
    assignees = [
        str(a["login"])
        for a in ((issue.get("assignees") or {}).get("nodes") or [])
        if isinstance(a, dict) and a.get("login")
    ]
    labels = [
        str(lbl["name"])
        for lbl in ((issue.get("labels") or {}).get("nodes") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    ]
    labels_lower = {lbl.lower() for lbl in labels}

    if assignees:
        signals.append(
            GateSignal(
                "ASSIGNED",
                Verdict.CAUTION,
                f"Issue already assigned to {', '.join(assignees)}.",
            )
        )

    # Internal bot gates (e.g., pydantic-ai's pydanty)
    if (
        "pydanty:is-working" in labels_lower
        or ("pydanty:triage-completed" in labels_lower and "pydanty:skip" not in labels_lower)
    ):
        signals.append(
            GateSignal(
                "BOT_CLAIMED",
                Verdict.SKIP,
                "Internal automation bot (pydanty) is active on this issue.",
            )
        )

    # Triage gate
    if "triage" in labels_lower or "needs-triage" in labels_lower:
        signals.append(
            GateSignal(
                "TRIAGE_GATE",
                Verdict.CAUTION,
                "Issue has a triage label; verify maintainers accept PRs before triage clears.",
            )
        )

    # 5. CONTRIBUTING.md & comment gate checks
    contributing_text = _extract_contributing_text(repo_data)
    contrib_lower = contributing_text.lower()
    if "accepted" in contrib_lower and "label" in contrib_lower and "accepted" not in labels_lower:
        signals.append(
            GateSignal(
                "ACCEPTED_LABEL_GATE",
                Verdict.CAUTION,
                "CONTRIBUTING.md mentions an 'accepted' label gate not present on this issue.",
            )
        )

    comments = (issue.get("comments") or {}).get("nodes") or []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        body = str(comment.get("body") or "")
        body_lower = body.lower()
        author = ((comment.get("author") or {}).get("login")) or "unknown"

        if "does not accept pull requests from forks" in body_lower or (
            "createpullrequest" in body_lower and "permissions" in body_lower
        ):
            signals.append(
                GateSignal(
                    "FORK_PR_BLOCKED",
                    Verdict.SKIP,
                    f"Comment from @{author} reports fork PR creation is restricted.",
                )
            )
        elif "vouch" in body_lower and ("draft pr" in body_lower or "open a pr" in body_lower):
            signals.append(
                GateSignal(
                    "VOUCH_GATE",
                    Verdict.CAUTION,
                    "Repo requires a contributor vouch before opening a PR.",
                )
            )
        elif "wait until maintainers remove the triage" in body_lower:
            signals.append(
                GateSignal(
                    "TRIAGE_BOT_HOLD",
                    Verdict.CAUTION,
                    "Maintainer bot instructs waiting for triage/approval removal before PR.",
                )
            )
        elif author == "pydanty" and "pydanty:skip" not in labels_lower:
            signals.append(
                GateSignal(
                    "BOT_CLAIMED",
                    Verdict.SKIP,
                    "Internal bot @pydanty already triaged/claimed this issue.",
                )
            )

        if _PR_LINK_COMMENT_RE.search(body) or _FORK_COMPARE_RE.search(body):
            signals.append(
                GateSignal(
                    "COMMENT_FIX_MENTIONED",
                    Verdict.CAUTION,
                    f"@{author} referenced a PR/compare branch in comments; inspect before coding.",
                )
            )

    # Deduplicate signals by (code, summary)
    deduped: list[GateSignal] = []
    seen: set[tuple[str, str]] = set()
    for sig in signals:
        key = (sig.code, sig.summary)
        if key not in seen:
            seen.add(key)
            deduped.append(sig)

    verdict = Verdict.GO
    if any(s.severity == Verdict.SKIP for s in deduped):
        verdict = Verdict.SKIP
    elif any(s.severity == Verdict.CAUTION for s in deduped):
        verdict = Verdict.CAUTION

    pr_nodes = (repo_data.get("pullRequests") or {}).get("nodes") or []
    velocity = compute_velocity([p for p in pr_nodes if isinstance(p, dict)])

    return PreflightReport(
        target=target,
        title=title,
        url=url,
        state=state,
        verdict=verdict,
        signals=deduped,
        competing_prs=list(competing.values()),
        velocity=velocity,
    )


def _build_headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "gh-pr-preflight/0.1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def run_preflight(
    target_raw: str,
    *,
    token: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> PreflightReport:
    """Query GitHub GraphQL + REST Search APIs and return a PreflightReport."""
    target = parse_issue_target(target_raw)
    headers = _build_headers(token)

    with httpx.Client(headers=headers, timeout=20.0, transport=transport) as client:
        gql_resp = client.post(
            GITHUB_GRAPHQL_URL,
            json={
                "query": ISSUE_PREFLIGHT_QUERY,
                "variables": {
                    "owner": target.owner,
                    "repo": target.repo,
                    "number": target.number,
                },
            },
        )
        gql_resp.raise_for_status()
        payload = gql_resp.json()
        if payload.get("errors"):
            messages = "; ".join(str(e.get("message", e)) for e in payload["errors"])
            raise RuntimeError(f"GitHub GraphQL error: {messages}")

        repo_data = (payload.get("data") or {}).get("repository")
        if not isinstance(repo_data, dict):
            raise ValueError(f"Repository '{target.owner}/{target.repo}' not found.")

        search_prs: list[dict[str, Any]] = []
        search_resp = client.get(
            f"{GITHUB_REST_URL}/search/issues",
            params={
                "q": f"repo:{target.owner}/{target.repo} is:pr is:open {target.number}",
                "per_page": 10,
            },
        )
        if search_resp.status_code == 200:
            items = search_resp.json().get("items") or []
            pattern = re.compile(rf"(?<!\d)#?{target.number}(?!\d)")
            for item in items:
                if not isinstance(item, dict):
                    continue
                text = f"{item.get('title', '')}\n{item.get('body', '')}"
                if pattern.search(text):
                    search_prs.append(item)

        return evaluate_preflight(repo_data, search_prs=search_prs)


def scan_repo_issues(
    repo_slug: str,
    *,
    limit: int = 10,
    token: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> list[PreflightReport]:
    """Fetch recent open issues in `owner/repo` and run pre-flight evaluation on each."""
    parts = repo_slug.strip().split("/")
    if len(parts) != 2 or not all(parts):
        raise ValueError(f"Invalid repository slug '{repo_slug}'. Expected 'owner/repo'.")
    owner, repo = parts
    headers = _build_headers(token)

    with httpx.Client(headers=headers, timeout=20.0, transport=transport) as client:
        resp = client.post(
            GITHUB_GRAPHQL_URL,
            json={
                "query": REPO_OPEN_ISSUES_QUERY,
                "variables": {"owner": owner, "repo": repo, "limit": limit},
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errors"):
            messages = "; ".join(str(e.get("message", e)) for e in payload["errors"])
            raise RuntimeError(f"GitHub GraphQL error: {messages}")

        nodes = (
            (((payload.get("data") or {}).get("repository") or {}).get("issueNumbers") or {}).get(
                "nodes"
            )
            or []
        )
        reports: list[PreflightReport] = []
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("number"), int):
                reports.append(
                    run_preflight(
                        f"{owner}/{repo}#{node['number']}",
                        token=token,
                        transport=transport,
                    )
                )
        return reports
