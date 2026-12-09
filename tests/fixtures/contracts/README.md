# External contract fixtures

Each file is the output of a real producer, not a hand-written guess. `tests/test_contract_external.py` feeds them to
the consumers (`render`, `record`, `resolve`, `prepare`) and, where the producer is installed, checks them against the
producer itself. Captured 2026-12-09 on agent-verify-loop 0.5.3 and agent-vault 0.3.4. Account ids, user names, paths
and SHAs in the fixtures are placeholders; the key sets and value types are the producers'.

Producer paths below are relative to the sibling checkouts in `/Users/dmitromykhailiuk/Desktop/npm-packages`.

| Fixture | Producer | How it was captured |
|---|---|---|
| `vloop-judge-standalone-fail.json` | `agent-verify-loop/skills/verify-loop/lib/vlooplib/verdict.py:976-1179` (`judge_attempt`): finding records `786-815`, role info `891-894`, top level `1168-1177`, blocking and downgrade rules `653-756` and `827-835`, specialist dedupe `941-968`. Printed by `vloop findings --run <id> --json` (`lib/vlooplib/loop.py:1566-1578`). | The real `judge_attempt` run on a temp run dir (`kind: "standalone"`, roles reviewer, security and perf). It holds a reviewer blocker with file and line, a downgraded reviewer finding (`downgraded_from: "major"`), a reviewer finding that duplicates the security finding (`blocking: false`, `duplicate_of`, severity still `major`), a blocking security major, an advisory perf minor plus a perf major downgraded by `advisory role`, and `suggestions[]` from two roles. |
| `vloop-judge-standalone-pass.json` | `agent-verify-loop/skills/verify-loop/lib/vlooplib/verdict.py:976-1179` (`judge_attempt`), the same producer as the fail fixture. | The real `judge_attempt`: a passing reviewer with one minor finding and a passing advisory perf role with one minor finding. |
| `reviewer-verdict-schema2.json` | `agent-verify-loop/skills/verify-loop/schema/reviewer.schema.json` (whole file); normalizer `verdict.py:440-470`; builders `agent-verify-loop/tests/test_verdict.py:25-40`. | Written to the schema: `schema: 2`, `suggestion`, `guardrail_ref`, `end_line`, an unknown extra field and a `null` line. Live tests validate it against the schema file. |
| `vault-resolve-initialized.json` | `agent-vault/skills/vault/lib/vaultlib/cli.py:92-101` (`cmd_resolve`, prints `Ctx.to_dict()`). | Real `vault resolve --cwd <repo with a vault>` output; paths, slug and remote replaced by placeholders. |
| `vault-resolve-nogit.json` | `agent-vault/skills/vault/lib/vaultlib/cli.py:92-101` (`cmd_resolve`), the same producer as the initialized fixture. | Real `vault resolve --cwd <temp non-git dir>` output (`initialized: false`, `slug: null`, exit 0). |
| `vault-guardrails.json` | `agent-vault/skills/vault/lib/vaultlib/cli.py:774-787` (`cmd_guardrails`) and `core.py:1716-1770` (`_guardrail`, `guardrails`). | Real `vault guardrails --format json` envelope (`contract`, `schema`, `conventions`, `architecture`, `adrs`) with one `must` convention item built from the producer's item keys. With no vault the real command prints nothing and exits 0. |
| `vault-covering.json` | `agent-vault/skills/vault/lib/vaultlib/cli.py:664-690` (`cmd_covering`). | Real item keys `{link, title, summary, type, stale}`. With no vault, or no match, the real command prints nothing (not `[]`) and exits 0. |
| `gh-pr-view.json` | `gh pr view <n> --repo <o>/<r> --json number,title,body,author,baseRefName,headRefName,baseRefOid,headRefOid,url` (gh manual, `gh pr view --help` JSON fields); consumer `skills/review-pr/lib/prreviewlib/hosts.py:36-55`. | gh's documented field names; `author` carries `id`, `is_bot`, `login`, `name`. |
| `gh-pulls-files.json` | GitHub REST `GET /repos/{owner}/{repo}/pulls/{pull_number}/files` (docs.github.com, "List pull requests files"); consumer `remote_diff.py:435-475` (`github_files_patch`). | Documented response items: a modified file with `patch`, a pure rename with `previous_filename` and no `patch`, an added binary without `patch`. |
| `aws-get-pull-request.json` | `aws codecommit get-pull-request` (AWS CLI reference, CodeCommit `GetPullRequest`); consumer `hosts.py:58-84`. | Documented shape with `pullRequestTargets[0]` (`sourceReference`, `destinationReference`, `sourceCommit`, `destinationCommit`, `mergeBase`, `mergeMetadata`). The account id is AWS's documentation placeholder `123456789012`. |
| `aws-get-differences.json` | `aws codecommit get-differences` (AWS CLI reference, CodeCommit `GetDifferences`); consumer `remote_diff.py:293-325` (`pair_differences`), `373-410`. | The merged response the AWS CLI prints without pagination flags (no `NextToken`). `changeType` is `A`, `M` or `D` only; the rename is a `D` and an `A` with the same `blobId`. |

Fixtures that mirror a real command's output are regenerated from the producer. When a producer changes, the live tests
in `test_contract_external.py` fail first.
