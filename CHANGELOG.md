# Changelog

## 0.1.2

- Test fixtures use the placeholder host `github.enterprise.example` instead of a real internal hostname.

## 0.1.1

- A `review-pr` worker now starts its reviewer agents (vloop roles, `pr-vault-check`, `visual-reviewer`) in the foreground, so its turn ends only once they returned. Before, it started them in the background and herdr-agent (< 0.5.3) closed the worker with an interim message. `$VL spawn` lines stay background Bash calls; only herdr-agents 0.5.3 protects them from the race.

## 0.1.0

First release.

- `/review-pr <pull request URL>` reviews a github.com or AWS CodeCommit pull request. It finds the matching local clone from the session's folder (or `AGENT_PR_REVIEW_ROOTS`) and works there by absolute paths, without changing the user's branch, HEAD, index or working tree.
- Local mode (a clone with an initialized vault): fetch into a temporary detached worktree, the agent-verify-loop standalone review (`vloop begin --standalone --roles reviewer`, with the security and perf specialists when triage asks for them) and the new read-only `agent-pr-review:pr-vault-check` agent in parallel.
- Visual mode (no clone, no vault or no vault CLI): nothing is fetched, cloned or initialized. The diff comes from `gh` or the CodeCommit API, and `agent-verify-loop:verify-reviewer` reviews the patch with no git and no files written.
- One self-contained, read-only HTML page per review in GitHub "Files changed" style (file tree, unified/split diff, highlighting, light/dark, mobile layout, summary panel and finding markers; no network requests), written to `AGENT_PR_REVIEW_OUT` or `~/pr-reviews`.
- Deleting reviews: automatic pruning after every review (`AGENT_PR_REVIEW_KEEP_DAYS`, default 14, `0` turns it off) and `/review-pr clean [all|<N>d|<url>]`. Only files the plugin wrote are ever deleted.
- Inside Herdr, the main session delegates the flow to one `review-pr` worker tab; clone choices and `clean all` confirmations come back to main as hand-backs.
- CLI `agent-pr-review`: `version`, `resolve`, `prepare`, `task`, `record`, `render`, `cleanup`, `prune`. Python ≥ 3.10, stdlib only.
