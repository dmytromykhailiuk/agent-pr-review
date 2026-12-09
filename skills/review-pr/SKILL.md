---
name: review-pr
description: Review a pull request from its link (github.com or AWS CodeCommit console URL) with the agent-verify-loop reviewer (plus the security and perf specialists when triage asks for them) and a vault-conflict check, then write one read-only GitHub-style HTML diff page. For a pull request link only, never for working-tree or session changes. Use on "/review-pr <url>", "review PR <url>", "зроби рев'ю PR <url>", "переглянь пулреквест <url>". Also deletes old generated review pages - "/review-pr clean [all|<N>d|<url>]", "видали старі рев'ю PR".
argument-hint: "<pull request URL> | clean [all|<N>d|<pull request URL>]"
allowed-tools: Bash(${CLAUDE_PLUGIN_ROOT}/skills/review-pr/bin/agent-pr-review *)
---

# review-pr

Arguments: `$ARGUMENTS`

**Paths.** `<skill_md>` is the absolute path of this file (`${CLAUDE_PLUGIN_ROOT}/skills/review-pr/SKILL.md`).
`$APR` is `${CLAUDE_PLUGIN_ROOT}/skills/review-pr/bin/agent-pr-review` as an absolute path (needs `python3` ≥ 3.10).
Always type `$APR` the same way, so the permission rule matches. Every `$APR` command prints one JSON document; on an
error it exits 2 and prints `{"error": "<code>", "message": "..."}` on stderr.

**Language.** Everything shown to the user (questions, the report, error explanations) is in the user's language
(Ukrainian for this user). Commands, paths, finding ids and code stay as they are.

**Which section.** `clean` as the first argument → section "Clean". Anything else → section "Run". Before either,
section "Where to run" decides who runs it.

## Where to run

Check the environment once: `echo "HERDR_ENV=$HERDR_ENV HERDR_AGENT_DEPTH=$HERDR_AGENT_DEPTH"`.

### Herdr, depth 0 (`HERDR_ENV=1` and `HERDR_AGENT_DEPTH` empty or `0`)

The main session runs no review command itself. It launches exactly one non-interactive worker with one background
Bash call (`run_in_background: true`), in one single line, with absolute paths, no `&&` and no `$()`, and no `--kind`
(the worker gets full tools):

`"$HERDR_AGENT" run review-pr --model <model> --effort <effort> --cwd <session cwd> --prompt '<prompt>'`

| Request | `<model>` | `<effort>` | `<prompt>` |
|---|---|---|---|
| a review | `sonnet` | `medium` | `Run the review-pr flow: read <skill_md> and follow section 'Run' for <url>` (append ` --clone <path>` after a clone choice) |
| `clean …` | `haiku` | `low` | `Run the review-pr flow: read <skill_md> and follow section 'Clean' for <argument or "no argument">` (append ` (confirmed by the user)` after a `clean all` confirmation) |

- `<session cwd>` is the session's own working directory, absolute. Never pass a `$TMPDIR` path (or any review
  workdir) as `--cwd`.
- `<skill_md>` and every path in the prompt are absolute. A URL that contains a single quote is not a pull request link:
  ask for the link again instead of launching.
- A review without a URL: ask for the link with AskUserQuestion before launching.
- Wait for the notification; do not poll. The worker's stdout is its final message.

What to do with the result (exit code of `"$HERDR_AGENT" run`):

- **Exit 0, a report.** Relay it unchanged: do not shorten, soften or reorder it. Make sure the HTML path stands on its
  own line, absolute.
- **Exit 0, hand-back `{"needs":"clone_choice","url":"…","clones":[…]}`.** Several local clones match the pull request.
  Ask the user with AskUserQuestion which clone to use (one option per `clones[].path`, with its remote), then launch
  the worker again with the same line and ` --clone <path>` appended to the prompt.
- **Exit 0, hand-back `{"needs":"confirm_clean_all","files":[…]}`.** Ask the user with AskUserQuestion whether to delete
  every listed review (say how many and show the paths). On yes, launch the `clean` worker again with
  ` (confirmed by the user)` appended to the prompt. On no, say that nothing was deleted.
- **Exit 3 (a permission or folder-trust dialog).** Show the user the dialog snapshot from stderr and ask how to answer.
  Never answer it yourself. Send only what the user chose (`"$HERDR_AGENT" keys <id> <keys>`), then
  `"$HERDR_AGENT" wait <id> --close`. `<id>` is the agent id (`review-pr-<6 hex>`) from stderr.
- **Exit 4 (timeout, still running).** Run `"$HERDR_AGENT" wait <id> --close` (in the background) and handle its result
  the same way.
- **Exit 5 or 7, or exit 1.** Tell the user the review did not finish and why (from stderr). Do not run the flow in the
  main session instead.

### Depth ≥ 1 (inside the worker or another sub-agent), or outside Herdr

Run section "Run" or "Clean" yourself, in this session, the way `/verify-review` runs its review in-session: the agents
are started with the Agent tool. Do not delegate the flow to another agent: a nested sub-agent cannot start the reviewers.

**Worker or session.** You are a **worker** when your prompt starts with `Run the review-pr flow:`. A worker can never ask
the user: wherever a step below says "ask", a worker returns the hand-back JSON in a ```json fence as its whole final
message and stops. A **session** asks with AskUserQuestion.

## Run

The flow never changes the user's checkout: `$APR` finds the clone and every later step takes absolute paths
(`git -C`, `vloop --repo`, `vault --cwd`). Never `cd`.

1. **The link.** The pull request URL is the first argument. If there is none, a session asks for it with
   AskUserQuestion; a worker reports that the link is missing and stops. An optional `--clone <path>` follows the
   URL.
2. **Resolve.** Pick a PR file path: `<scratchpad>/apr-<repo>-<id>.json` when the session has a scratchpad, else
   `$TMPDIR/apr-<repo>-<id>.json` (use the repo name and id from the URL). Run:

   `$APR resolve '<url>' --cwd <session cwd> [--clone <path>] --json > <pr file>`

   Then read `<pr file>`. Errors: see "Errors".
   - `reason: multiple_clones`: a worker returns `{"needs":"clone_choice","url":"<url>","clones":[…]}` (the `clones`
     array as printed) and stops. A session asks which clone to use and runs `resolve` again with `--clone <path>`.
   - Note for the report: the repo, `clone` (or none), `mode` and `reason`. `mode: visual` means nothing is fetched,
     cloned or initialized; say why: `no_clone` (no local clone found), `no_vault` (the clone has no initialized vault),
     `vault_cli_missing` (the agent-vault CLI is not installed).
   - `$VL` below is `tools.vloop` from this JSON (absolute).
3. **Prepare.** `$APR prepare --pr-file <pr file> --json`. Keep `workdir` (and in local mode `worktree`,
   `vloop_target`, `brief_file`). If `prepare` fails it removes its own workdir: report the error and stop (there is
   nothing to clean up).
4. **Local mode** (`mode: local`). Start both of these in one message:
   - **vloop review:**
     `$VL begin --standalone --roles reviewer --target <vloop_target> --repo <worktree> --ux off --focus "Pull request review: <title>" --brief-file <brief_file>`
     - In `<title>`, drop the characters `"`, `` ` ``, `$` and `\`.
     - Never add `--review`, `--model` or `--no-triage`: they turn triage off, and with it the security and perf
       specialists. Triage decides on them.
   - **vault task:** `$APR task vault --workdir <workdir> --json`.

   Then start every agent in one message. A **session** starts them in the background (`run_in_background: true`). A
   **worker** (its prompt starts with `Run the review-pr flow:`) starts them in the foreground, so its turn ends only
   once they returned. A worker ignores `run_in_background: true` in vloop's `next:` header and in `/verify-review` §2: it starts every Agent call in one message in the foreground and continues with "As the agents finish" once they all returned. The agents:
   - every role the vloop `next:` lines print, exactly as `/verify-review` §2 does: the Agent tool with the printed
     `subagent_type`, the printed prompt and the printed model. If a role's agent is not installed, use a general-purpose
     agent whose prompt starts with `Read <vloop plugin>/agents/<agent>.md and follow it as your instructions.`
     followed by the printed prompt (`<vloop plugin>` is three levels above `$VL`'s `bin` folder).
   - `Agent(subagent_type="agent-pr-review:pr-vault-check")` with the content of the `task_file` as its prompt. If it
     is not installed, a general-purpose agent whose prompt starts with
     `Read ${CLAUDE_PLUGIN_ROOT}/agents/pr-vault-check.md and follow it as your instructions.` followed by the task.

   If a `next:` line is a `$VL spawn <role> --run <id>` line instead, run it as its own background Bash call, also in a worker: the herdr-agent race for these calls is closed only by herdr-agents 0.5.3. Exit 3:
   a session shows the dialog and asks the user (never answers it), then runs what they chose and
   `$VL spawn-wait <role> --run <id>`; a worker cannot ask, so it reports the blocked role in the report. Exit 4: later
   `$VL spawn-wait <role> --run <id>`.

   As the agents finish:
   - vloop roles: `$VL collect --run <id>`. For each verdict it reports missing, record that agent's final message:
     `$VL record <role> --run <id> <<'APR_EOF'` + the final message + `APR_EOF`.
   - vault: always pipe the final message into `$APR record vault --workdir <workdir> <<'APR_EOF'` + the final message +
     `APR_EOF`. Agents never write verdict files; `record` is the only writer.
   - When every vloop role is in: `$VL judge --run <id>`. Keep its printed report for the report.
5. **Visual mode** (`mode: visual`):
   - `$APR task visual-reviewer --workdir <workdir> --json`;
   - start `Agent(subagent_type="agent-verify-loop:verify-reviewer")` with the content of the
     `task_file` as its prompt. If that agent is not installed, use a general-purpose agent whose prompt starts with
     `Read <path> and follow it as your instructions.` followed by the task, where `<path>` is
     `<vloop plugin>/agents/verify-reviewer.md` (from `tools.vloop`), else the newest
     `~/.claude/plugins/cache/*/agent-verify-loop/*/agents/verify-reviewer.md`. A session starts it in the background
     (`run_in_background: true`); a worker starts it in the foreground, as in step 4, and continues once it returned;
   - pipe its final message into `$APR record reviewer --workdir <workdir> <<'APR_EOF'` + the final message + `APR_EOF`.

   There is no triage, no specialist and no vault check in visual mode.
6. **A bad verdict.** If `record` fails with `bad_verdict`, ask that agent once (SendMessage, when you can continue it)
   for only its verdict in a ```json fence and record that. If it fails again, leave the role unrecorded: the page
   shows it as INCONCLUSIVE, and the report says so.
7. **Read the verdicts** you need for the report: `<workdir>/verdicts/vault.json` (local) or
   `<workdir>/verdicts/reviewer.json` (visual). They are removed by `cleanup`.
8. **Render**, only after `judge` (local mode): `$APR render --workdir <workdir> [--vloop-run <id>] --json`. Pass
   `--vloop-run <id>` in local mode (also when `judge` failed: the vloop roles then show as INCONCLUSIVE). Keep `html`,
   `result` and `counts`.
9. **Auto-prune:** `$APR prune --auto --keep <html> --json`. It deletes reviews older than `AGENT_PR_REVIEW_KEEP_DAYS`
   days (default 14; `0` turns it off) and never the page just written. A prune error goes into the report; it does not
   fail the review.
10. **Cleanup:** `$APR cleanup --workdir <workdir> --json`. Always run it once a workdir exists, also after a failure in
    steps 4–9, but only after every agent you started has finished or been closed: the reviewers read the worktree. If
    an agent is still running and cannot be closed, do not run it; give the user the exact `$APR cleanup` line instead.

After a failure in steps 4–8, skip what depends on the failed step, still render when `diff.patch` exists, then prune
and clean up.

### Report

In the user's language, in this order:

1. The result line: `PASS`, `FAIL` or `INCONCLUSIVE` from `render`, with the counts.
2. The repo, the clone that was used (or "no clone"), and the mode with its reason. In visual mode: nothing was
   fetched, cloned or initialized, and why.
3. Local mode: vloop's judge report as printed (status line, blocking findings with file:line, scenario and fix, minor
   findings, suggestions). Never soften, drop or add findings. `perf` and `ux` findings are advisory.
4. The vault conflicts from `verdicts/vault.json` (local mode), or the reviewer findings from `verdicts/reviewer.json`
   (visual mode): blocking first (file:line, problem, suggestion), then the others and the suggestions.
5. The HTML page, its absolute path on its own line:

   `/abs/path/to/<repo>-pr-<id>-<sha7>.html`

6. How many old reviews the auto-prune removed, if any (or its error).

A worker's final message is exactly this report (or a hand-back JSON), nothing else.

### Errors

Map the error code to a short message with its fix:

| Code | Message and fix |
|---|---|
| `bad_url` | Not a pull request link. Expected `https://github.com/<owner>/<repo>/pull/<n>` or a CodeCommit console link `…/codesuite/codecommit/repositories/<repo>/pull-requests/<id>…`. |
| `unsupported_host` | Only github.com and AWS CodeCommit are supported (no GitHub Enterprise). |
| `gh_missing` / `gh_auth` | Install the GitHub CLI, or run `gh auth login`. |
| `aws_missing` / `aws_auth` | Install the AWS CLI, or run `aws sso login --profile <profile>`. The profile comes from `AGENT_PR_REVIEW_AWS_PROFILE`, then `AWS_PROFILE`, then the aws default; set `AGENT_PR_REVIEW_AWS_PROFILE` when the default is wrong. |
| `pr_not_found` | The pull request does not exist or this account cannot see it (for CodeCommit: check the region and the AWS profile). |
| `vloop_missing` | Install agent-verify-loop, or set `VLOOP_CLI`. |
| `fetch_failed` | The fetch from the clone's remote failed. For a CodeCommit clone, switch the global git profile to the one with the CodeCommit credential helper. If an agent-worktree task is active on this repo, run the review outside the task or after `/finish-task`. A clone in an unexpected place: set `AGENT_PR_REVIEW_ROOTS`. |
| `sha_missing` | The pull request's commits are not reachable after the fetch (force-pushed or deleted branch): run the review again. |
| `bad_verdict` | An agent's final message had no valid verdict (step 6). |
| `workdir_missing` | The review workdir is gone: run the review again. |

## Clean

Deletes generated review pages. Map the argument after `clean`:

| Argument | Command |
|---|---|
| none | `$APR prune --older-than-days <KEEP_DAYS> --json` |
| `all` | `$APR prune --all --json` |
| `<N>d` (e.g. `7d`, `0d`) | `$APR prune --older-than-days <N> --json` |
| a pull request URL | `$APR prune --pr-url '<url>' --json` |

- `<KEEP_DAYS>` is `AGENT_PR_REVIEW_KEEP_DAYS` (read it with `echo "$AGENT_PR_REVIEW_KEEP_DAYS"`), default 14. When it
  is `0`, the no-argument form would delete every review: treat it as `all`.
- Anything else: explain the accepted forms and stop.
- **`all` needs a confirmation.** First run `$APR prune --all --dry-run --json`. If it lists nothing, report "nothing to
  delete". Otherwise a session asks with AskUserQuestion (how many, and the paths) and runs `$APR prune --all --json`
  only on yes. A worker whose prompt does not say `(confirmed by the user)` returns
  `{"needs":"confirm_clean_all","files":[…]}` (the `removed` list of the dry run) and stops; with that phrase it runs
  `$APR prune --all --json`.
- `prune` only ever deletes files `render` wrote: regular files directly in the output dir with the review name and the
  generator tag. Other files are never touched.

Report in the user's language: the absolute path of every deleted file, one per line, or "nothing to delete", and the
output dir.

## Rules

- Never fetch, clone or initialize anything in visual mode, even when a clone exists.
- Never `cd`, never change the user's branch, HEAD, index or working tree, and never edit project files.
- Never post comments, reviews or approvals to the pull request.
- Never run `vault init` (or any vault write command).
- Never pass `--review`, `--model` or `--no-triage` to `vloop begin`.
- Never pass a `$TMPDIR` path (or the review workdir) as `herdr-agent run --cwd`.
- Agents never write verdict files: their final messages go through `$APR record`.
- Delete review files only through `$APR prune`, never with a shell delete command.
- Never approve a sub-agent's permission or folder-trust dialog on the user's behalf.
