import re
import unittest

from _base import REPO

from prreviewlib import cli

SKILL = REPO / "skills" / "review-pr" / "SKILL.md"
AGENT = REPO / "agents" / "pr-vault-check.md"
README = REPO / "README.md"
CHANGELOG = REPO / "CHANGELOG.md"


def read_skill():
    return SKILL.read_text(encoding="utf-8")


def frontmatter(text):
    if not text.startswith("---\n"):
        raise AssertionError("SKILL.md does not start with a frontmatter block")
    end = text.index("\n---\n", 4)
    fields = {}
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[a-z][a-z-]*", key):
            raise AssertionError(f"frontmatter line is not `key: value`: {line!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        fields[key] = value
    return fields, text[end + len("\n---\n"):]


def section(body, title):
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    if not m:
        raise AssertionError(f"SKILL.md has no section {title!r}")
    return m.group(1)


def subcommands():
    parser = cli.build_parser()
    for action in parser._actions:
        if getattr(action, "choices", None) and isinstance(action.choices, dict):
            return set(action.choices)
    raise AssertionError("cli.build_parser() has no subcommands")


def launch_lines(text):
    return [line for line in text.splitlines() if re.search(r"\brun review-pr\b", line)]


class FrontmatterTest(unittest.TestCase):
    def setUp(self):
        self.fields, self.body = frontmatter(read_skill())

    def test_name_hint_and_allowed_tools(self):
        self.assertEqual(self.fields["name"], "review-pr")
        self.assertEqual(self.fields["argument-hint"], "<pull request URL> | clean [all|<N>d|<pull request URL>]")
        self.assertEqual(self.fields["allowed-tools"],
                         "Bash(${CLAUDE_PLUGIN_ROOT}/skills/review-pr/bin/agent-pr-review *)")

    def test_model_invocation_stays_allowed(self):
        self.assertNotIn("disable-model-invocation", self.fields)

    def test_description_is_for_a_pull_request_link_and_names_clean(self):
        desc = self.fields["description"]
        self.assertIn("pull request link", desc)
        self.assertIn("/review-pr <url>", desc)
        self.assertIn("/review-pr clean", desc)
        self.assertIn("working-tree", desc)
        for trigger in ("review PR <url>", "зроби рев'ю PR <url>", "переглянь пулреквест <url>",
                        "видали старі рев'ю PR"):
            self.assertIn(trigger, desc)


class CliReferenceTest(unittest.TestCase):
    def test_every_apr_command_is_a_real_subcommand(self):
        text = read_skill()
        used = set(re.findall(r"\$APR\s+([a-z][a-z-]*)", text))
        self.assertTrue(used, "SKILL.md names no `$APR <command>`")
        unknown = used - subcommands()
        self.assertFalse(unknown, f"SKILL.md uses unknown subcommands: {sorted(unknown)}")
        self.assertTrue({"resolve", "prepare", "task", "record", "render", "prune", "cleanup"} <= used)

    def test_apr_is_the_plugin_cli(self):
        self.assertIn("`$APR` is `${CLAUDE_PLUGIN_ROOT}/skills/review-pr/bin/agent-pr-review`", read_skill())

    def test_the_vault_agent_exists(self):
        self.assertTrue(AGENT.is_file())
        self.assertIn("agent-pr-review:pr-vault-check", read_skill())

    def test_the_vault_agent_states_its_read_only_and_evidence_rules(self):
        text = AGENT.read_text(encoding="utf-8")
        end = text.index("\n---\n", 4)
        fields = dict(line.partition(":")[::2] for line in text[4:end].splitlines() if ":" in line)
        fields = {k: v.strip() for k, v in fields.items()}
        body = text[end:]
        self.assertEqual(fields["name"], "pr-vault-check")
        self.assertEqual([t.strip() for t in fields["tools"].split(",")], ["Read", "Grep", "Glob", "Bash"])
        self.assertEqual(fields["model"], "sonnet")
        flat = re.sub(r"\s+", " ", body)
        for needle in ("write no file", "Never write the verdict to a file", "Run no vault CLI command",
                       "no git command that writes", "Evidence rule", "a quote of the rule or note",
                       "the conflicting diff line", "A finding without both quotes is not a finding"):
            with self.subTest(needle=needle):
                self.assertIn(needle, flat)
        for needle in ("violated `must` convention", "violated accepted ADR", "broken documented feature contract"):
            with self.subTest(blocker=needle):
                self.assertIn(needle, flat)
        for needle in ("```json", 'role `vault`', "V1, V2"):
            with self.subTest(verdict=needle):
                self.assertIn(needle, flat)


class HerdrDelegationTest(unittest.TestCase):
    def setUp(self):
        self.text = read_skill()
        self.where = section(frontmatter(self.text)[1], "Where to run")

    def test_depth_zero_branch_exists(self):
        self.assertIn("HERDR_ENV=1", self.where)
        self.assertIn("HERDR_AGENT_DEPTH", self.where)
        self.assertIn("depth 0", self.where)

    def test_exactly_one_worker_launch_line(self):
        lines = launch_lines(self.text)
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        m = re.search(r"`([^`]*\brun review-pr\b[^`]*)`", line)
        self.assertIsNotNone(m, "the launch line is not one inline code span on one line")
        cmd = m.group(1)
        self.assertTrue(cmd.startswith('"$HERDR_AGENT" run review-pr '), cmd)
        self.assertNotIn("&&", cmd)
        self.assertNotIn("$(", cmd)
        self.assertNotIn("--kind", cmd)
        self.assertNotIn("--agent", cmd)
        self.assertRegex(cmd, r"--model <model> --effort <effort>")
        cwd = re.search(r"--cwd (\S+(?: \S+)?)", cmd).group(1)
        self.assertEqual(cwd, "<session cwd>")
        self.assertNotRegex(cmd, r"--cwd\s+\S*(TMPDIR|/tmp|/var/folders|workdir)")
        self.assertIn("--prompt '<prompt>'", cmd)

    def test_worker_models_and_prompts(self):
        self.assertRegex(self.where, r"\| a review \| `sonnet` \| `medium` \|")
        self.assertRegex(self.where, r"\| `clean …` \| `haiku` \| `low` \|")
        self.assertIn("Run the review-pr flow: read <skill_md> and follow section 'Run' for <url>", self.where)
        self.assertIn("follow section 'Clean'", self.where)
        self.assertIn("run_in_background: true", self.where)

    def test_tmpdir_is_never_the_cwd(self):
        self.assertIn("Never pass a `$TMPDIR` path", self.where)
        self.assertIn("Never pass a `$TMPDIR` path (or the review workdir) as `herdr-agent run --cwd`", self.text)

    def test_exit_codes(self):
        self.assertIn("Exit 3", self.where)
        self.assertIn("Never answer it yourself", self.where)
        self.assertIn("Exit 4", self.where)
        self.assertIn('`"$HERDR_AGENT" wait <id> --close`', self.where)

    def test_in_session_branch_for_depth_one_and_outside_herdr(self):
        self.assertIn("### Depth ≥ 1 (inside the worker or another sub-agent), or outside Herdr", self.where)
        self.assertIn("/verify-review", self.where)

    def test_hand_backs(self):
        self.assertIn('{"needs":"clone_choice"', self.text)
        self.assertIn('{"needs":"confirm_clean_all"', self.text)
        self.assertIn("--clone <path>", self.where)
        self.assertIn("(confirmed by the user)", self.where)
        self.assertIn("AskUserQuestion", self.where)

    def test_no_herdr_agent_launches_of_named_agents(self):
        bad = [line for line in self.text.splitlines() if re.search(r"\brun\b[^\n]*--agent\b", line)]
        self.assertEqual(bad, [])

    def test_no_rm_commands(self):
        bad = [line for line in self.text.splitlines() if re.search(r"(?<![A-Za-z-])rm\s+-?[\w\"'$<./~]", line)]
        self.assertEqual(bad, [])


class RunFlowTest(unittest.TestCase):
    def setUp(self):
        self.text = read_skill()
        self.run = section(frontmatter(self.text)[1], "Run")

    def test_both_modes(self):
        self.assertIn("**Local mode** (`mode: local`)", self.run)
        self.assertIn("**Visual mode** (`mode: visual`)", self.run)
        for reason in ("no_clone", "no_vault", "vault_cli_missing", "multiple_clones"):
            self.assertIn(reason, self.run)

    def test_vloop_begin_line(self):
        begins = [line for line in self.run.splitlines() if "begin --standalone" in line]
        self.assertEqual(len(begins), 1, begins)
        line = begins[0]
        for flag in ("--roles reviewer", "--target <vloop_target>", "--repo <worktree>", "--ux off",
                     "--focus \"Pull request review: <title>\"", "--brief-file <brief_file>"):
            self.assertIn(flag, line)
        for flag in ("--review", "--model", "--no-triage", "--security", "--perf"):
            self.assertNotIn(flag, line.replace("Pull request review", ""))

    def test_agents_and_records(self):
        self.assertIn('Agent(subagent_type="agent-pr-review:pr-vault-check")', self.run)
        self.assertIn('Agent(subagent_type="agent-verify-loop:verify-reviewer")', self.run)
        self.assertIn("$APR record vault --workdir <workdir> <<'APR_EOF'", self.run)
        self.assertIn("$APR record reviewer --workdir <workdir> <<'APR_EOF'", self.run)
        self.assertIn("$VL collect --run <id>", self.run)
        self.assertIn("agents/verify-reviewer.md", self.run)

    def test_worker_starts_agents_in_the_foreground(self):
        self.assertIn("A worker ignores `run_in_background: true`", self.run)
        self.assertIn("in the foreground", self.run)
        self.assertIn("A **session** starts them in the background (`run_in_background: true`)", self.run)

    def test_closing_order(self):
        order = ["$VL judge --run <id>", "$APR render --workdir", "$APR prune --auto --keep <html> --json",
                 "$APR cleanup --workdir <workdir> --json"]
        positions = [self.run.index(step) for step in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("only after `judge`", self.run)
        self.assertIn("only after every agent you started has finished or been closed", self.run)
        self.assertIn("also after a failure", self.run)

    def test_report_in_the_users_language_with_the_html_path(self):
        self.assertIn("in the user's language", self.text)
        report = self.run[self.run.index("### Report"):]
        self.assertIn("In the user's language", report)
        self.assertIn("absolute path on its own line", report)
        self.assertIn("auto-prune", report)

    def test_error_codes_have_a_fix(self):
        errors = self.run[self.run.index("### Errors"):]
        for code in ("bad_url", "unsupported_host", "gh_missing", "gh_auth", "aws_missing", "aws_auth",
                     "pr_not_found", "vloop_missing", "fetch_failed", "sha_missing", "bad_verdict",
                     "workdir_missing"):
            self.assertIn(f"`{code}`", errors)
        for fix in ("gh auth login", "aws sso login --profile", "AGENT_PR_REVIEW_AWS_PROFILE",
                    "AGENT_PR_REVIEW_ROOTS", "git profile", "/finish-task"):
            self.assertIn(fix, errors)


class CleanSectionTest(unittest.TestCase):
    def setUp(self):
        self.clean = section(frontmatter(read_skill())[1], "Clean")

    def test_argument_mapping(self):
        for row in ("| none | `$APR prune --older-than-days <KEEP_DAYS> --json` |",
                    "| `all` | `$APR prune --all --json` |",
                    "`$APR prune --older-than-days <N> --json` |",
                    "| a pull request URL | `$APR prune --pr-url '<url>' --json` |"):
            self.assertIn(row, self.clean)

    def test_all_is_confirmed_first(self):
        self.assertIn("$APR prune --all --dry-run --json", self.clean)
        self.assertIn("AskUserQuestion", self.clean)
        self.assertIn('{"needs":"confirm_clean_all"', self.clean)

    def test_reports_deleted_paths(self):
        self.assertIn("nothing to delete", self.clean)
        self.assertIn("absolute path of every deleted file", self.clean)


class RulesTest(unittest.TestCase):
    def test_rules(self):
        rules = section(frontmatter(read_skill())[1], "Rules")
        for rule in ("Never fetch, clone or initialize anything in visual mode", "Never `cd`",
                     "never edit project files", "Never post comments", "Never run `vault init`",
                     "Never pass `--review`, `--model`", "only through `$APR prune`"):
            self.assertIn(rule, rules)


class DocsTest(unittest.TestCase):
    def test_readme_sections(self):
        text = README.read_text(encoding="utf-8")
        for heading in ("## What it does", "## Requirements", "## Install", "## Environment variables", "## Modes",
                        "## Herdr delegation", "## Direct vault reads", "## Output and deleting reviews",
                        "## CLI reference"):
            self.assertIn(heading, text)
        for var in ("AGENT_PR_REVIEW_AWS_PROFILE", "AGENT_PR_REVIEW_ROOTS", "AGENT_PR_REVIEW_OUT",
                    "AGENT_PR_REVIEW_KEEP_DAYS", "VLOOP_CLI", "AGENT_VAULT_CLI"):
            self.assertIn(f"`{var}`", text)
        for command in subcommands():
            self.assertIn(f"| `{command}", text)

    def test_changelog_release_heading(self):
        text = CHANGELOG.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^## 0\.1\.1$")
        self.assertNotIn("Unreleased", text)


if __name__ == "__main__":
    unittest.main()
