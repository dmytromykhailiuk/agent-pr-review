# agent-pr-review

A Claude Code plugin that reviews a pull request from its link. `/review-pr <url>` finds the local clone, runs the
agent-verify-loop reviewer (plus the security and perf specialists when triage asks for them) and a vault-conflict
check, reports the result in chat and writes one read-only GitHub-style HTML diff page you can read on a phone.

## What it does

| Piece | What it does |
|---|---|
| `review-pr` skill | `/review-pr <pull request URL>` runs the review; `/review-pr clean [all\|<N>d\|<url>]` deletes old review pages. For a pull request link only, never for working-tree changes. |
| `agent-pr-review:pr-vault-check` agent | Read-only. Checks the diff against the project vault (guardrails, accepted ADRs, decisions, documented feature contracts) and reports a conflict only with evidence: a quoted rule or note plus the conflicting diff line. |
| `agent-pr-review` CLI | Resolves the link, finds the clone, fetches into a temporary worktree or builds the diff remotely, writes agent task files, records verdicts, renders the HTML page, prunes old pages and cleans up. Python ≥ 3.10, stdlib only. |

Supported hosts: github.com (through `gh`) and AWS CodeCommit console links (through the `aws` CLI):

```
https://github.com/<owner>/<repo>/pull/<n>[/files|/commits]
https://<region>.console.aws.amazon.com/codesuite/codecommit/repositories/<repo>/pull-requests/<id>[/changes|/details|/activity|/commits][?region=<region>]
```

Other hosts (e.g. GitHub Enterprise) are refused with `unsupported_host`.

## Requirements

- Claude Code and git.
- Python ≥ 3.10.
- agent-verify-loop: the `vloop` CLI and the `verify-*` agents.
- agent-vault, optional: without it every review is visual.
- `gh` (authenticated with `gh auth login`) for GitHub, and/or the `aws` CLI with a live session for CodeCommit.

## Install

Local marketplace:

```
/plugin marketplace add /Users/<you>/Desktop/npm-packages/agent-pr-review
/plugin install agent-pr-review@agent-pr-review
```

Or from GitHub: `/plugin marketplace add dmytromykhailiuk/agent-pr-review`. Run the tests with
`python3 -m unittest discover -s tests -v`.

## Usage

```
/review-pr https://github.com/acme/widgets/pull/42
/review-pr https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/17/changes
/review-pr clean
/review-pr clean 7d
/review-pr clean all
/review-pr clean https://github.com/acme/widgets/pull/42
```

The skill can also be triggered in words, but only with a link: "review PR <url>", "зроби рев'ю PR <url>".

## Environment variables

| Variable | Meaning |
|---|---|
| `AGENT_PR_REVIEW_AWS_PROFILE` | AWS profile for CodeCommit. Falls back to `AWS_PROFILE`, then the aws default. |
| `AGENT_PR_REVIEW_ROOTS` | Extra `:`-separated folders to search for clones, besides the session's folder. |
| `AGENT_PR_REVIEW_OUT` | Output folder of the HTML pages. Default `~/pr-reviews`. |
| `AGENT_PR_REVIEW_KEEP_DAYS` | Automatic pruning deletes pages older than this many days. Default `14`; `0` turns it off. |
| `VLOOP_CLI` | Absolute path of the `vloop` CLI. Otherwise `PATH`, then the newest plugin-cache copy. |
| `AGENT_VAULT_CLI` | Absolute path of the `vault` CLI (`VERIFY_VAULT_CLI` is read too). Otherwise `PATH`, then the newest plugin-cache copy. |

Set them in the `env` block of `~/.claude/settings.json` or export them.

## Modes

Claude Code cannot change a session's working directory, so "switching to the repo" means that the CLI finds the clone
and every later step uses its absolute path. The report says which clone was used.

The clone search looks at the git repo of the session's folder, git repos below it (depth ≤ 4, skipping
`node_modules`, `.git`, `.worktrees`, `.agent-session`, `dist`, `build`, `.venv`, `venv`) and every root in
`AGENT_PR_REVIEW_ROOTS`. A clone matches when one of its remotes points at the pull request's repository. When several
clones match, you are asked which one to use.

**Local mode.** A matching clone exists and `vault resolve` reports an initialized vault.

1. `git fetch --no-tags <remote> <head ref> <base ref>` in the clone. Local branches, HEAD, the index and the working
   tree are never touched; only objects, remote-tracking refs and the worktree registry change.
2. A detached worktree at the head commit under `$TMPDIR/agent-pr-review/<repo>-<id>-<time>/wt`.
3. `vloop begin --standalone --roles reviewer --target <merge-base>..<head> --repo <worktree> --ux off` with a brief
   built from the pull request title and description. Triage decides on the security and perf specialists.
4. In parallel, `pr-vault-check` checks the diff against the vault's guardrails, covering notes, decisions and ADRs.
5. `vloop judge`, then the HTML page, the automatic prune and the cleanup of the worktree and the workdir.

**Visual mode.** No clone (`no_clone`), a clone without an initialized vault (`no_vault`), or no vault CLI
(`vault_cli_missing`). Nothing is fetched, cloned or initialized, even when a clone exists.

- The diff comes from the host: `gh pr diff` (falling back to the `pulls/<n>/files` patches for very large pull
  requests), or CodeCommit `get-differences` plus `get-blob`, turned into a unified diff.
- Head versions of the changed files are kept next to it (capped at 60 files and 1.5 MB).
- `agent-verify-loop:verify-reviewer` reviews the patch with a task from this plugin: no git, no files written. There is
  no triage, no specialist and no vault check.

In both modes agents never write verdict files: their final messages are piped into `agent-pr-review record`, which
validates and stores them.

## Herdr delegation

Inside Herdr (with the herdr-agents plugin), the main session at depth 0 runs in orchestrator
mode and runs no commands itself. There `/review-pr` launches exactly one non-interactive worker tab
(`herdr-agent run review-pr`, sonnet/medium for a review, haiku/low for `clean`) with the session's folder as its cwd.
The worker runs the flow and starts the reviewers with the Agent tool in the foreground and waits for them; main relays its report unchanged.

A worker cannot ask questions, so it hands back:

- `{"needs":"clone_choice", …}` when several clones match: main asks and relaunches it with `--clone <path>`;
- `{"needs":"confirm_clean_all", …}` for `/review-pr clean all`: main asks and relaunches it with the confirmation.

A permission or folder-trust dialog in the worker (exit 3) is shown to you; it is never answered on your behalf.

Outside Herdr, and inside any Herdr sub-agent, the session runs the flow itself, like `/verify-review`.

## Direct vault reads

The usual rule is that only the agent-vault `vault-keeper` agent touches a vault. `pr-vault-check` is a deliberate
exception: it reads the vault notes directly (Read, Grep, Glob), read-only, because `vault-keeper search` writes back to
the vault. It runs no `vault` command and writes no file. The `vault guardrails` and `vault covering` calls that feed it
are made by the CLI and write nothing either. `vault init` is never run.

## Output and deleting reviews

The page is one self-contained HTML file: file tree, unified and split diffs with highlighting, light and dark theme,
a summary panel with the result and every role's counts, and finding markers at their file and line. It is read-only:
no comments, scores or submit, and it makes no network requests. "Viewed" checkboxes are kept in `localStorage`.

- Folder: `AGENT_PR_REVIEW_OUT`, else `~/pr-reviews`. Name: `<repo>-pr-<id>-<head sha7>.html`. The report prints its
  absolute path on its own line. The file is never uploaded.
- **Automatic:** after every review, pages older than `AGENT_PR_REVIEW_KEEP_DAYS` days (default 14) are deleted. The page
  just written is always kept. `0` turns this off.
- **Manual:** `/review-pr clean` (older than `AGENT_PR_REVIEW_KEEP_DAYS`), `/review-pr clean <N>d`,
  `/review-pr clean <pull request URL>` (every page of that pull request) and `/review-pr clean all` (asks first).
- Only regular files directly in the output folder are deleted, and only when the name matches
  `<repo>-pr-<id>-<sha7>.html` and the first 4 KB carry `<meta name="generator" content="agent-pr-review">`. No
  recursion, no symlinks; other files are never touched.

## CLI reference

`skills/review-pr/bin/agent-pr-review <command>`. Every command prints one JSON document on stdout (`--json` is
accepted). Errors go to stderr as `{"error": "<code>", "message": "..."}` with exit 2.

| Command | Arguments | Output |
|---|---|---|
| `version` | `--json` | `{"name":"agent-pr-review","version":"0.1.2","contract":1}` |
| `resolve <url>` | `--cwd <dir>` `[--clone <path>]` | the PR JSON: host, repo, id, title, refs and SHAs, `clones`, `clone`, `vault`, `mode`, `reason`, `tools` |
| `prepare` | `--pr-file <path>` | `{"workdir","mode","worktree"?,"patch","files","additions","deletions","vloop_target"?,"brief_file"?}` |
| `task <vault\|visual-reviewer>` | `--workdir <dir>` | `{"role","agent","task_file"}` |
| `record <vault\|reviewer>` | `--workdir <dir>`, an agent's final message or raw verdict JSON on stdin (or `--file`) | `{"role","verdict","findings":<n>}`; writes `verdicts/<role>.json` |
| `render` | `--workdir <dir>` `[--vloop-run <id>]` `[--out <dir>]` | `{"html","result":"PASS\|FAIL\|INCONCLUSIVE","counts"}` |
| `cleanup` | `--workdir <dir>` | `{"removed_worktree","removed_workdir"}` |
| `prune` | one of `--auto`, `--all`, `--older-than-days <N>`, `--pr-url <url>`; `[--keep <path>]` `[--out <dir>]` `[--dry-run]` | `{"out_dir","removed":[paths],"kept","dry_run"}` |

Error codes: `bad_url`, `unsupported_host`, `gh_missing`, `gh_auth`, `aws_missing`, `aws_auth`, `pr_not_found`,
`vloop_missing`, `fetch_failed`, `sha_missing`, `bad_verdict`, `workdir_missing`.

**Result rule.** With a vloop run, vloop's judged result decides for its roles. A vault `blocker`, or a reviewer
`blocker` in visual mode, makes the result `FAIL`. A non-advisory role that is inconclusive or missing makes it
`INCONCLUSIVE`. Otherwise it is `PASS`. Perf and UX findings are advisory and never fail the result.

## License

MIT
