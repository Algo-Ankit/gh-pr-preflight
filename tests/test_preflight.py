"""Tests for gh_pr_preflight using httpx.MockTransport."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from gh_pr_preflight import (
    Verdict,
    evaluate_preflight,
    parse_issue_target,
    run_preflight,
)


def _base_repo_payload(
    *,
    number: int = 56532,
    title: str = "Proxy throughput regression",
    state: str = "OPEN",
    assignees: list[str] | None = None,
    labels: list[str] | None = None,
    linked_prs: list[dict[str, Any]] | None = None,
    timeline_prs: list[dict[str, Any]] | None = None,
    comments: list[dict[str, Any]] | None = None,
    contributing_text: str = "Fork, branch, and open a PR with tests.",
    forking_allowed: bool = True,
) -> dict[str, Any]:
    return {
        "nameWithOwner": "BerriAI/litellm",
        "forkingAllowed": forking_allowed,
        "isArchived": False,
        "contributing": {"text": contributing_text},
        "githubContributing": None,
        "issue": {
            "number": number,
            "title": title,
            "state": state,
            "url": f"https://github.com/BerriAI/litellm/issues/{number}",
            "assignees": {"nodes": [{"login": u} for u in (assignees or [])]},
            "labels": {"nodes": [{"name": lbl} for lbl in (labels or [])]},
            "closedByPullRequestsReferences": {"nodes": linked_prs or []},
            "timelineItems": {"nodes": timeline_prs or []},
            "comments": {"nodes": comments or []},
        },
        "pullRequests": {
            "nodes": [
                {
                    "number": 100,
                    "createdAt": "2026-12-05T10:00:00Z",
                    "mergedAt": "2026-12-05T14:00:00Z",
                    "authorAssociation": "CONTRIBUTOR",
                },
                {
                    "number": 101,
                    "createdAt": "2026-12-05T10:00:00Z",
                    "mergedAt": "2026-12-05T18:00:00Z",
                    "authorAssociation": "MEMBER",
                },
            ]
        },
    }


def _mock_transport(
    repo_payload: dict[str, Any],
    search_items: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/graphql":
            return httpx.Response(200, json={"data": {"repository": repo_payload}})
        if request.url.path == "/search/issues":
            return httpx.Response(200, json={"items": search_items or []})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_parse_issue_target_variants() -> None:
    slug = parse_issue_target("BerriAI/litellm#56532")
    assert (slug.owner, slug.repo, slug.number) == ("BerriAI", "litellm", 56532)

    url = parse_issue_target("https://github.com/BerriAI/litellm/issues/56532#issuecomment-1")
    assert (url.owner, url.repo, url.number) == ("BerriAI", "litellm", 56532)

    with pytest.raises(ValueError):
        parse_issue_target("not-a-valid-target")


def test_hidden_competing_pr_triggers_skip() -> None:
    payload = _base_repo_payload(
        number=56626,
        linked_prs=[
            {
                "number": 56642,
                "title": "fix: charge session spend",
                "state": "OPEN",
                "url": "https://github.com/BerriAI/litellm/pull/56642",
                "author": {"login": "contributor1"},
            }
        ],
    )
    report = run_preflight(
        "BerriAI/litellm#56626",
        token="test-token",
        transport=_mock_transport(payload),
    )
    assert report.verdict == Verdict.SKIP
    assert any(s.code == "COMPETING_PR" for s in report.signals)
    assert report.competing_prs[0]["number"] == 56642


def test_bot_claimed_and_fork_blocked_trigger_skip() -> None:
    bot_payload = _base_repo_payload(
        number=16349,
        labels=["bug", "pydanty:is-working"],
    )
    bot_report = evaluate_preflight(bot_payload)
    assert bot_report.verdict == Verdict.SKIP
    assert any(s.code == "BOT_CLAIMED" for s in bot_report.signals)

    fork_payload = _base_repo_payload(
        number=5716,
        comments=[
            {
                "body": "The repo does not accept pull requests from forks.",
                "author": {"login": "dev1"},
            }
        ],
    )
    fork_report = evaluate_preflight(fork_payload)
    assert fork_report.verdict == Verdict.SKIP
    assert any(s.code == "FORK_PR_BLOCKED" for s in fork_report.signals)


def test_triage_and_accepted_gates_trigger_caution() -> None:
    triage_payload = _base_repo_payload(
        number=32515,
        labels=["triage"],
        comments=[
            {
                "body": (
                    "Please wait until maintainers remove the triage or approval label "
                    "before opening a pull request."
                ),
                "author": {"login": "mastra-bot"},
            }
        ],
    )
    triage_report = evaluate_preflight(triage_payload)
    assert triage_report.verdict == Verdict.CAUTION
    codes = {s.code for s in triage_report.signals}
    assert {"TRIAGE_GATE", "TRIAGE_BOT_HOLD"} <= codes

    accepted_payload = _base_repo_payload(
        number=8229,
        contributing_text="An issue must receive the `accepted` label before a PR is reviewed.",
    )
    accepted_report = evaluate_preflight(accepted_payload)
    assert accepted_report.verdict == Verdict.CAUTION
    assert any(s.code == "ACCEPTED_LABEL_GATE" for s in accepted_report.signals)


def test_clean_high_velocity_issue_returns_go() -> None:
    payload = _base_repo_payload(number=56532, labels=["bug"])
    report = run_preflight(
        "BerriAI/litellm#56532",
        token="test-token",
        transport=_mock_transport(payload),
    )
    assert report.verdict == Verdict.GO
    assert report.signals == []
    assert report.velocity.sampled_merged_prs == 2
    assert report.velocity.external_merged_prs == 1
    assert report.velocity.external_merge_ratio == 0.5
    assert report.velocity.median_merge_hours == 6.0
    assert json.loads(json.dumps(report.to_dict()))["verdict"] == "GO"
