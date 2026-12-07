# gh-pr-preflight

A fast CLI and GitHub Action integrating with the **GitHub GraphQL & REST APIs** to prevent wasted open-source PRs.

Before you clone a repo or spend hours writing a fix, `gh-pr-preflight` checks an issue in one GraphQL round-trip for:
1. **Hidden Competing PRs:** Queries `closedByPullRequestsReferences`, timeline `CROSS_REFERENCED_EVENT`s, and open PR search so you never build a fix that already has an open/merged PR.
2. **Repository Contribution Gates:** Inspects `CONTRIBUTING.md`, issue labels, and bot/maintainer comments for silent blockers (`triage` holds, `accepted`-label gates, vouch requirements, internal claim bots, or fork-PR restrictions).
3. **Maintainer Merge Velocity:** Samples the last 20 merged PRs to report external contributor merge ratio and median time-to-merge.

## Installation

```bash
uv tool install git+https://github.com/Algo-Ankit/gh-pr-preflight
```

Or run locally with `uv`:

```bash
uv run gh-pr-preflight BerriAI/litellm#56532
```

## CLI Usage

```bash
# Check a specific issue (URL or owner/repo#number)
gh-pr-preflight https://github.com/BerriAI/litellm/issues/56532
gh-pr-preflight BerriAI/litellm#56626 --json

# Scan the 10 newest open issues in a repository
gh-pr-preflight --scan BerriAI/litellm --limit 10
```

Authentication uses `GITHUB_TOKEN`, `GH_TOKEN`, or `gh auth token`.

## GitHub Action Usage

```yaml
- uses: Algo-Ankit/gh-pr-preflight@v0.1.0
  with:
    target: owner/repo#123
    github_token: ${{ secrets.GITHUB_TOKEN }}
```

## Support & Contact

- Bug reports & feature requests: https://github.com/Algo-Ankit/gh-pr-preflight/issues

## License

MIT — see [LICENSE](LICENSE).
