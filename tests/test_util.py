import json
import os
import re
import unittest
from pathlib import Path

from _base import IsolatedTestCase

from prreviewlib import util
from prreviewlib.errors import CommandError, PrReviewError


class RunTest(IsolatedTestCase):
    def test_returns_stdout(self):
        self.assertEqual(util.run(["echo", "hi"]), "hi\n")

    def test_passes_input_and_cwd(self):
        self.assertEqual(util.run(["cat"], input="abc"), "abc")
        self.assertEqual(util.run(["pwd"], cwd=self.work).strip(), str(self.work))

    def test_failure_raises_command_error_with_streams(self):
        self.make_tool("boom")
        self.set_canned("boom", "stderr", "bad thing")
        self.set_canned("boom", "exit", "3")
        with self.assertRaises(CommandError) as cm:
            util.run(["boom"])
        self.assertEqual((cm.exception.returncode, cm.exception.stderr, cm.exception.missing), (3, "bad thing", False))

    def test_check_false_returns_stdout_on_failure(self):
        self.make_tool("boom")
        self.set_canned("boom", "stdout", "partial")
        self.set_canned("boom", "exit", "1")
        self.assertEqual(util.run(["boom"], check=False), "partial")

    def test_missing_executable(self):
        with self.assertRaises(CommandError) as cm:
            util.run(["definitely-not-installed-xyz"])
        self.assertTrue(cm.exception.missing)

    def test_env_is_used(self):
        env = dict(os.environ, APR_X="42")
        self.assertEqual(util.run(["sh", "-c", "printf %s \"$APR_X\""], env=env), "42")


class GitTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo("r", files={"f.txt": "one\ntwo\nthree\n"})
        self.base = self.git(self.repo, "rev-parse", "HEAD").strip()
        self.head = self.commit_files(self.repo, {"f.txt": "one\n2\nthree\n"})

    def diff(self):
        return util.run_git(self.repo, ["diff", *util.DIFF_FLAGS, self.base, self.head])

    def test_diff_flags_do_not_contain_the_subcommand(self):
        self.assertNotIn("diff", util.DIFF_FLAGS)

    def test_diff_headers_keep_a_b_prefixes_with_noprefix_config(self):
        self.git(self.repo, "config", "diff.noprefix", "true")
        text = self.diff()
        self.assertIn("diff --git a/f.txt b/f.txt", text)
        self.assertIn("--- a/f.txt", text)
        self.assertIn("+++ b/f.txt", text)

    def test_diff_headers_keep_prefixes_with_mnemonic_config(self):
        self.git(self.repo, "config", "diff.mnemonicPrefix", "true")
        self.assertIn("diff --git a/f.txt b/f.txt", self.diff())

    def test_user_diff_config_does_not_change_context_or_color(self):
        self.git(self.repo, "config", "diff.context", "1")
        self.git(self.repo, "config", "color.diff", "always")
        text = self.diff()
        self.assertNotIn("\x1b[", text)
        self.assertIn("@@ -1,3 +1,3 @@", text)

    def test_non_ascii_paths_are_not_quoted(self):
        head = self.commit_files(self.repo, {"café.txt": "x\n"})
        text = util.run_git(self.repo, ["diff", *util.DIFF_FLAGS, self.head, head])
        self.assertIn("b/café.txt", text)

    def test_ambient_git_dir_is_ignored(self):
        os.environ["GIT_DIR"] = str(self.root / "nowhere")
        self.assertEqual(util.run_git(self.repo, ["rev-parse", "HEAD"]).strip(), self.head)

    def test_failure_raises_command_error(self):
        with self.assertRaises(CommandError):
            util.run_git(self.repo, ["rev-parse", "--verify", "nope^{commit}"])


class GhTest(IsolatedTestCase):
    def gh(self, stdout="", stderr="", exit_code=0):
        self.make_tool("gh")
        self.set_canned("gh", "stdout", stdout)
        self.set_canned("gh", "stderr", stderr)
        self.set_canned("gh", "exit", str(exit_code))

    def assertGhError(self, code, **kw):
        self.gh(**kw)
        with self.assertRaises(PrReviewError) as cm:
            util.run_gh(["pr", "view", "1"])
        self.assertEqual(cm.exception.code, code)
        return cm.exception

    def test_json_and_text_output(self):
        self.gh(stdout='{"number": 7}')
        self.assertEqual(util.run_gh(["pr", "view", "7"], json=True), {"number": 7})
        self.assertEqual(util.run_gh(["pr", "diff", "7"]), '{"number": 7}')
        self.assertEqual(self.calls("gh"), [["pr", "view", "7"], ["pr", "diff", "7"]])

    def test_missing_gh(self):
        with self.assertRaises(PrReviewError) as cm:
            util.run_gh(["pr", "view", "1"])
        self.assertEqual(cm.exception.code, "gh_missing")

    def test_auth_errors(self):
        for stderr in ("To get started with GitHub CLI, please run:  gh auth login",
                       "You are not logged into any GitHub hosts.", "HTTP 401: Bad credentials (https://api.github.com/graphql)"):
            err = self.assertGhError("gh_auth", stderr=stderr, exit_code=4)
            self.assertIn("gh auth login", err.message)

    def test_not_found(self):
        self.assertGhError("pr_not_found", stderr="GraphQL: Could not resolve to a PullRequest with the number of 9. (repository.pullRequest)", exit_code=1)
        self.assertGhError("pr_not_found", stderr="gh: Not Found (HTTP 404)", exit_code=1)

    def test_other_failure_keeps_stderr(self):
        err = self.assertGhError("fetch_failed", stderr="HTTP 406: diff exceeded the maximum number of lines", exit_code=1)
        self.assertIn("diff exceeded the maximum number of lines", err.message)

    def test_invalid_json(self):
        self.gh(stdout="not json")
        with self.assertRaises(PrReviewError) as cm:
            util.run_gh(["pr", "view", "1"], json=True)
        self.assertEqual(cm.exception.code, "fetch_failed")


class AwsTest(IsolatedTestCase):
    def aws(self, stdout="", stderr="", exit_code=0):
        self.make_tool("aws")
        self.set_canned("aws", "stdout", stdout)
        self.set_canned("aws", "stderr", stderr)
        self.set_canned("aws", "exit", str(exit_code))

    def assertAwsError(self, code, profile="work", **kw):
        self.aws(**kw)
        with self.assertRaises(PrReviewError) as cm:
            util.run_aws(["codecommit", "get-pull-request", "--pull-request-id", "5"], "eu-west-1", profile)
        self.assertEqual(cm.exception.code, code)
        return cm.exception

    def test_builds_the_command_line(self):
        self.aws(stdout='{"pullRequest": {}}')
        out = util.run_aws(["codecommit", "get-pull-request", "--pull-request-id", "5"], "eu-west-1", "work")
        self.assertEqual(out, {"pullRequest": {}})
        self.assertEqual(self.calls("aws"), [[
            "codecommit", "get-pull-request", "--pull-request-id", "5",
            "--output", "json", "--region", "eu-west-1", "--profile", "work",
        ]])

    def test_no_profile_and_no_region_flags_when_unset(self):
        self.aws(stdout="{}")
        util.run_aws(["codecommit", "list-repositories"], None, None)
        argv = self.calls("aws")[0]
        self.assertNotIn("--profile", argv)
        self.assertNotIn("--region", argv)
        self.assertEqual(argv[-2:], ["--output", "json"])

    def test_empty_stdout_is_an_empty_dict(self):
        self.aws()
        self.assertEqual(util.run_aws(["codecommit", "x"], "r", None), {})

    def test_missing_aws(self):
        with self.assertRaises(PrReviewError) as cm:
            util.run_aws(["codecommit", "x"], "r", None)
        self.assertEqual(cm.exception.code, "aws_missing")

    def test_auth_errors_name_the_sso_login(self):
        for stderr in ("An error occurred (ExpiredToken) when calling the GetPullRequest operation: The security token included in the request is expired",
                       "Unable to locate credentials. You can configure credentials by running \"aws configure\".",
                       "Error loading SSO Token: Token for https://x.awsapps.com/start does not exist",
                       "The SSO session associated with this profile has expired or is otherwise invalid."):
            err = self.assertAwsError("aws_auth", stderr=stderr, exit_code=255)
            self.assertIn("aws sso login --profile work", err.message)

    def test_auth_error_without_profile_uses_placeholder(self):
        err = self.assertAwsError("aws_auth", profile=None, stderr="Unable to locate credentials.", exit_code=255)
        self.assertIn("aws sso login --profile <profile>", err.message)

    def test_not_found(self):
        self.assertAwsError("pr_not_found", stderr="An error occurred (PullRequestDoesNotExistException) when calling the GetPullRequest operation: Pull request 5 does not exist.", exit_code=254)

    def test_other_failure_keeps_stderr(self):
        err = self.assertAwsError("fetch_failed", stderr="Could not connect to the endpoint URL", exit_code=255)
        self.assertIn("Could not connect", err.message)


class OutDirTest(IsolatedTestCase):
    def test_default_is_home_pr_reviews(self):
        self.assertEqual(util.out_dir(), self.home / "pr-reviews")

    def test_env_overrides_default(self):
        os.environ["AGENT_PR_REVIEW_OUT"] = str(self.root / "env-out")
        self.assertEqual(util.out_dir(), self.root / "env-out")

    def test_argument_overrides_env(self):
        os.environ["AGENT_PR_REVIEW_OUT"] = str(self.root / "env-out")
        self.assertEqual(util.out_dir(str(self.root / "arg-out")), self.root / "arg-out")

    def test_tilde_is_expanded_and_result_is_absolute(self):
        os.environ["AGENT_PR_REVIEW_OUT"] = "~/somewhere"
        self.assertEqual(util.out_dir(), self.home / "somewhere")
        self.assertTrue(util.out_dir("rel/dir").is_absolute())

    def test_empty_env_falls_back_to_default(self):
        os.environ["AGENT_PR_REVIEW_OUT"] = ""
        self.assertEqual(util.out_dir(), self.home / "pr-reviews")

    def test_does_not_create_the_directory(self):
        self.assertFalse(util.out_dir().exists())


class FilesTest(IsolatedTestCase):
    def test_write_and_read_json_roundtrip_with_unicode(self):
        path = self.root / "a" / "b.json"
        util.write_json(path, {"title": "Рев'ю", "n": [1, 2]})
        self.assertEqual(util.read_json(path), {"title": "Рев'ю", "n": [1, 2]})
        self.assertIn("Рев'ю", path.read_text(encoding="utf-8"))
        self.assertTrue(path.read_text().endswith("\n"))

    def test_read_json_default(self):
        self.assertEqual(util.read_json(self.root / "missing.json", default=[]), [])
        bad = self.write(self.root / "bad.json", "{")
        self.assertEqual(util.read_json(bad, default={}), {})
        with self.assertRaises(OSError):
            util.read_json(self.root / "missing.json")
        with self.assertRaises(ValueError):
            util.read_json(bad)

    def test_atomic_write_replaces_and_leaves_no_temp_files(self):
        path = self.root / "f.txt"
        util.atomic_write(path, "one")
        util.atomic_write(path, b"two")
        self.assertEqual(path.read_bytes(), b"two")
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".f.txt")], [])

    def test_atomic_write_keeps_existing_mode(self):
        path = self.write(self.root / "x.sh", "a", mode=0o755)
        util.atomic_write(path, "b")
        self.assertEqual(path.stat().st_mode & 0o777, 0o755)

    def test_now_iso_is_utc_seconds(self):
        self.assertRegex(util.now_iso(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


if __name__ == "__main__":
    unittest.main()
