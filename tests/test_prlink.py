import argparse
import os
import unittest
from unittest import mock

from _base import GIT_BIN, IsolatedTestCase

from prreviewlib import prlink
from prreviewlib.errors import PrReviewError

BASE = "a" * 40
HEAD = "b" * 40
MERGE_BASE = "c" * 40

GH_URL = "https://github.com/acme/widgets/pull/7"
CC_URL = "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes?region=eu-west-1"
CC_DETAILS_URL = "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/details?region=eu-west-1"
GH_REMOTE = "https://github.com/Acme/Widgets.git"
CC_REMOTE = "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/widgets"

GH_PR = {
    "number": 7,
    "title": "Add widgets",
    "body": "Longer description",
    "author": {"login": "alice"},
    "baseRefName": "main",
    "headRefName": "feature/widgets",
    "baseRefOid": BASE,
    "headRefOid": HEAD,
    "url": GH_URL,
}
CC_PR = {
    "pullRequest": {
        "pullRequestId": "12",
        "title": "Widgets via CodeCommit",
        "description": "cc description",
        "authorArn": "arn:aws:sts::111122223333:assumed-role/Developer/bob@example.com",
        "pullRequestTargets": [
            {
                "repositoryName": "widgets",
                "sourceReference": "refs/heads/feature/widgets",
                "destinationReference": "refs/heads/main",
                "sourceCommit": HEAD,
                "destinationCommit": BASE,
                "mergeBase": MERGE_BASE,
            }
        ],
    }
}

VLOOP_VERSION = {"name": "agent-verify-loop", "version": "0.5.3", "contract": 1}
VAULT_VERSION = {"name": "agent-vault", "version": "0.3.4", "contract": 2, "contracts": [1, 2]}
VAULT_INITIALIZED = {"slug": "widgets", "initialized": True, "vault_dir": "/vaults/widgets", "repo_root": "/x"}
VAULT_EMPTY = {"slug": "widgets", "initialized": False, "vault_dir": "/vaults/widgets", "repo_root": "/x"}

VAULT_SCRIPT = """
if ARGV[:1] == ["version"]:
    emit("version")
elif ARGV[:1] == ["resolve"]:
    sys.stderr.write(canned("resolve_stderr", ""))
    emit("resolve")
    sys.exit(int(canned("resolve_exit", "0")))
else:
    fail("unexpected vault call", 3)
"""

VLOOP_SCRIPT = """
if ARGV[:1] == ["version"]:
    emit("version")
else:
    fail("unexpected vloop call", 3)
"""

ARGS_KEYS = [
    "contract", "url", "host", "owner", "repo", "id", "region", "aws_profile", "title", "description",
    "author", "base_ref", "head_ref", "base_fetch_ref", "head_fetch_ref", "base_sha", "head_sha",
    "merge_base", "clones", "clone", "vault", "mode", "reason", "tools",
]


class ParseTest(unittest.TestCase):
    def test_github_forms(self):
        for url in (
            "https://github.com/acme/widgets/pull/7",
            "https://github.com/acme/widgets/pull/7/",
            "https://github.com/acme/widgets/pull/7/files",
            "https://github.com/acme/widgets/pull/7/files/",
            "https://github.com/acme/widgets/pull/7/files/abcdef0123",
            "https://github.com/acme/widgets/pull/7/commits",
            "https://github.com/acme/widgets/pull/7/commits/abcdef0123",
            "https://github.com/acme/widgets/pull/7/checks",
            "https://github.com/acme/widgets/pull/7?diff=split",
            "https://github.com/acme/widgets/pull/7/files?w=1#diff-abc",
            "https://github.com/acme/widgets/pull/7#issuecomment-1",
            "http://github.com/acme/widgets/pull/7",
            "https://GitHub.com/acme/widgets/pull/7",
            "https://www.github.com/acme/widgets/pull/7",
            "  https://github.com/acme/widgets/pull/7\n",
        ):
            with self.subTest(url=url):
                parsed = prlink.parse(url)
                self.assertEqual(
                    {k: parsed[k] for k in ("host", "owner", "repo", "id", "region")},
                    {"host": "github", "owner": "acme", "repo": "widgets", "id": 7, "region": None},
                )

    def test_github_names_with_dots_dashes_and_underscores(self):
        parsed = prlink.parse("https://github.com/my-org/my_repo.js/pull/1234")
        self.assertEqual((parsed["owner"], parsed["repo"], parsed["id"]), ("my-org", "my_repo.js", 1234))

    def test_codecommit_forms(self):
        for url in (
            CC_URL,
            CC_DETAILS_URL,
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/activity?region=eu-west-1",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/commits?region=eu-west-1",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes",
            "https://console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes?region=eu-west-1",
            "https://us-east-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes?region=eu-west-1",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes?region=eu-west-1#frag",
        ):
            with self.subTest(url=url):
                parsed = prlink.parse(url)
                self.assertEqual(
                    {k: parsed[k] for k in ("host", "owner", "repo", "id", "region")},
                    {"host": "codecommit", "owner": None, "repo": "widgets", "id": 12, "region": "eu-west-1"},
                )

    def test_region_query_wins_over_the_host(self):
        parsed = prlink.parse(
            "https://us-east-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/3?region=eu-central-1"
        )
        self.assertEqual(parsed["region"], "eu-central-1")

    def test_region_comes_from_the_host_without_a_query(self):
        parsed = prlink.parse(
            "https://ap-southeast-2.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/3"
        )
        self.assertEqual(parsed["region"], "ap-southeast-2")

    def test_empty_region_query_falls_back_to_the_host(self):
        parsed = prlink.parse(
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/3?region="
        )
        self.assertEqual(parsed["region"], "eu-west-1")

    def test_percent_encoded_repo_name_is_decoded(self):
        parsed = prlink.parse(
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/my%2Drepo/pull-requests/3"
        )
        self.assertEqual(parsed["repo"], "my-repo")

    def test_parse_returns_the_stripped_url(self):
        self.assertEqual(prlink.parse("  " + GH_URL + "\n")["url"], GH_URL)

    def assertCode(self, url, code):
        with self.assertRaises(PrReviewError) as ctx:
            prlink.parse(url)
        self.assertEqual(ctx.exception.code, code, url)

    def test_bad_urls(self):
        for url in (
            "",
            "   ",
            None,
            42,
            "not a url",
            "github.com/acme/widgets/pull/7",
            "ftp://github.com/acme/widgets/pull/7",
            "git@github.com:acme/widgets.git",
            "https://",
            "https://github.com",
            "https://github.com/",
            "https://github.com/acme",
            "https://github.com/acme/widgets",
            "https://github.com/acme/widgets/pulls",
            "https://github.com/acme/widgets/issues/7",
            "https://github.com/acme/widgets/pull/",
            "https://github.com/acme/widgets/pull/abc",
            "https://github.com/acme/widgets/pull/0",
            "https://github.com/acme/widgets/pull/7/unknown",
            "https://github.com/acme/widgets/pull/-7",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/abc",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/0",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/nope?region=eu-west-1",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/commits",
            "https://eu-west-1.console.aws.amazon.com/s3/home",
            "https://console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12/changes",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/widgets/pull-requests/12?region=EU",
            "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/a%2Fb/pull-requests/12",
        ):
            with self.subTest(url=url):
                self.assertCode(url, "bad_url")

    def test_unsupported_hosts(self):
        for url in (
            "https://github.enterprise.example/acme/widgets/pull/7",
            "https://gitlab.com/acme/widgets/-/merge_requests/7",
            "https://bitbucket.org/acme/widgets/pull-requests/7",
            "https://example.com/acme/widgets/pull/7",
            "https://github.com.evil.example/acme/widgets/pull/7",
            "https://eu-west-1.console.aws.amazon.com.evil.example/codesuite/codecommit/repositories/widgets/pull-requests/12",
            "https://console.amazonaws-us-gov.com/codesuite/codecommit/repositories/widgets/pull-requests/12?region=us-gov-west-1",
        ):
            with self.subTest(url=url):
                self.assertCode(url, "unsupported_host")


def make_args(url, cwd=None, clone=None):
    return argparse.Namespace(url=url, cwd=str(cwd) if cwd else None, clone=str(clone) if clone else None, json=True)


class ResolveTestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.make_tool("gh")
        self.make_tool("aws")
        self.set_canned("gh", "stdout", GH_PR)
        self.set_canned("aws", "stdout", CC_PR)

    def install_vloop(self):
        self.make_tool("vloop", VLOOP_SCRIPT)
        self.set_canned("vloop", "version", VLOOP_VERSION)

    def install_vault(self, resolve=VAULT_INITIALIZED, exit_code=0):
        self.make_tool("vault", VAULT_SCRIPT)
        self.set_canned("vault", "version", VAULT_VERSION)
        self.set_canned("vault", "resolve", resolve)
        self.set_canned("vault", "resolve_exit", str(exit_code))

    def clone(self, relpath, url=GH_REMOTE):
        from pathlib import Path

        parent = self.work / Path(relpath).parent
        parent.mkdir(parents=True, exist_ok=True)
        return self.make_repo(Path(relpath).name, remote_url=url, parent=parent)

    def resolve(self, url=GH_URL, **kwargs):
        kwargs.setdefault("cwd", self.work)
        return prlink.cmd_resolve(make_args(url, **kwargs))

    def error_code(self, url=GH_URL, **kwargs):
        with self.assertRaises(PrReviewError) as ctx:
            self.resolve(url, **kwargs)
        return ctx.exception.code


class ResolveModesTest(ResolveTestCase):
    def test_github_local_mode_returns_the_documented_pr_json(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("group/some-dir")
        result = self.resolve()
        self.assertEqual(list(result), ARGS_KEYS)
        self.assertEqual(
            {k: result[k] for k in ARGS_KEYS if k not in ("clones", "tools")},
            {
                "contract": 1,
                "url": GH_URL,
                "host": "github",
                "owner": "acme",
                "repo": "widgets",
                "id": 7,
                "region": None,
                "aws_profile": None,
                "title": "Add widgets",
                "description": "Longer description",
                "author": "alice",
                "base_ref": "main",
                "head_ref": "feature/widgets",
                "base_fetch_ref": "main",
                "head_fetch_ref": "pull/7/head",
                "base_sha": BASE,
                "head_sha": HEAD,
                "merge_base": None,
                "clone": str(clone),
                "vault": {"initialized": True, "vault_dir": "/vaults/widgets", "slug": "widgets"},
                "mode": "local",
                "reason": "ok",
            },
        )
        self.assertEqual(result["clones"], [{"path": str(clone), "remote": "origin", "remote_url": GH_REMOTE}])
        self.assertEqual(result["tools"], {"vloop": str(self.bin / "vloop"), "vault": str(self.bin / "vault")})

    def test_both_codecommit_url_forms_return_the_documented_pr_json(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("projects/dir-with-another-name", url=CC_REMOTE)
        for url in (CC_URL, CC_DETAILS_URL):
            with self.subTest(url=url):
                result = self.resolve(url)
                self.assertEqual(list(result), ARGS_KEYS)
                self.assertEqual(
                    (result["host"], result["owner"], result["repo"], result["id"], result["region"]),
                    ("codecommit", None, "widgets", 12, "eu-west-1"),
                )
                self.assertEqual(
                    (result["title"], result["description"], result["author"]),
                    ("Widgets via CodeCommit", "cc description", "bob@example.com"),
                )
                self.assertEqual((result["base_ref"], result["head_ref"]), ("main", "feature/widgets"))
                self.assertEqual(
                    (result["base_fetch_ref"], result["head_fetch_ref"]),
                    ("refs/heads/main", "refs/heads/feature/widgets"),
                )
                self.assertEqual((result["base_sha"], result["head_sha"], result["merge_base"]), (BASE, HEAD, MERGE_BASE))
                self.assertEqual((result["mode"], result["reason"], result["clone"]), ("local", "ok", str(clone)))
                self.assertEqual(result["url"], url)

    def test_codecommit_uses_the_aws_profile_env_in_priority_order(self):
        self.install_vloop()
        self.install_vault()
        self.clone("c", url=CC_REMOTE)

        def profile_arg():
            argv = self.calls("aws")[-1]
            return argv[argv.index("--profile") + 1] if "--profile" in argv else None

        self.assertIsNone(self.resolve(CC_URL)["aws_profile"])
        self.assertIsNone(profile_arg())
        with mock.patch.dict(os.environ, {"AWS_PROFILE": "ambient"}):
            self.assertEqual(self.resolve(CC_URL)["aws_profile"], "ambient")
            self.assertEqual(profile_arg(), "ambient")
            with mock.patch.dict(os.environ, {"AGENT_PR_REVIEW_AWS_PROFILE": "chosen"}):
                self.assertEqual(self.resolve(CC_URL)["aws_profile"], "chosen")
                self.assertEqual(profile_arg(), "chosen")

    def test_github_never_sets_an_aws_profile_and_never_calls_aws(self):
        self.install_vloop()
        self.install_vault()
        self.clone("c")
        with mock.patch.dict(os.environ, {"AGENT_PR_REVIEW_AWS_PROFILE": "chosen"}):
            self.assertIsNone(self.resolve()["aws_profile"])
        self.assertEqual(self.calls("aws"), [])

    def test_clone_three_levels_deep_with_a_different_dir_name_is_found_from_a_parent(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("projects/copy_ravin_monoripo/ravin-monorepo", url=CC_REMOTE)
        result = self.resolve(CC_URL)
        self.assertEqual(result["clone"], str(clone))
        self.assertEqual(result["mode"], "local")

    def test_cwd_inside_the_repo(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("anywhere")
        sub = clone / "src"
        sub.mkdir()
        self.assertEqual(self.resolve(cwd=sub)["clone"], str(clone))

    def test_cwd_defaults_to_the_process_cwd(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("anywhere")
        previous = os.getcwd()
        os.chdir(clone)
        self.addCleanup(os.chdir, previous)
        result = prlink.cmd_resolve(make_args(GH_URL))
        self.assertEqual(result["clone"], str(clone))

    def test_extra_roots_from_the_environment(self):
        self.install_vloop()
        self.install_vault()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        clone = self.make_repo("c", remote_url=GH_REMOTE, parent=elsewhere)
        empty = self.work / "empty"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"AGENT_PR_REVIEW_ROOTS": str(elsewhere)}):
            self.assertEqual(self.resolve(cwd=empty)["clone"], str(clone))

    def test_vault_not_initialized_is_visual_no_vault(self):
        self.install_vloop()
        self.install_vault(resolve=VAULT_EMPTY)
        clone = self.clone("c")
        result = self.resolve()
        self.assertEqual((result["mode"], result["reason"]), ("visual", "no_vault"))
        self.assertEqual(result["vault"], {"initialized": False, "vault_dir": None, "slug": "widgets"})
        self.assertEqual(result["clone"], str(clone))

    def test_vault_resolve_failure_is_visual_no_vault(self):
        self.install_vloop()
        self.install_vault(exit_code=1)
        self.clone("c")
        result = self.resolve()
        self.assertEqual((result["mode"], result["reason"]), ("visual", "no_vault"))
        self.assertFalse(result["vault"]["initialized"])

    def test_vault_resolve_garbage_is_visual_no_vault(self):
        self.install_vloop()
        self.install_vault(resolve="not json")
        self.clone("c")
        self.assertEqual(self.resolve()["reason"], "no_vault")

    def test_vault_cli_missing_is_visual_vault_cli_missing(self):
        self.install_vloop()
        self.clone("c")
        result = self.resolve()
        self.assertEqual((result["mode"], result["reason"]), ("visual", "vault_cli_missing"))
        self.assertIsNone(result["tools"]["vault"])
        self.assertEqual(result["vault"], {"initialized": False, "vault_dir": None, "slug": None})

    def test_no_clone_is_visual_no_clone(self):
        self.install_vloop()
        self.install_vault()
        self.clone("other", url="https://github.com/other/thing.git")
        result = self.resolve()
        self.assertEqual((result["mode"], result["reason"]), ("visual", "no_clone"))
        self.assertEqual((result["clone"], result["clones"]), (None, []))
        self.assertEqual([c for c in self.calls("vault") if c[:1] == ["resolve"]], [])

    def test_vault_is_not_consulted_without_a_single_clone(self):
        self.install_vloop()
        self.install_vault()
        self.resolve()
        self.assertNotIn(["resolve"], [c[:1] for c in self.calls("vault")])

    def test_vault_resolve_is_called_with_the_clone(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("c")
        self.resolve()
        self.assertIn(["resolve", "--cwd", str(clone)], self.calls("vault"))

    def test_visual_mode_tolerates_a_missing_vloop(self):
        self.install_vault(resolve=VAULT_EMPTY)
        self.clone("c")
        result = self.resolve()
        self.assertEqual(result["mode"], "visual")
        self.assertIsNone(result["tools"]["vloop"])

    def test_local_mode_requires_vloop(self):
        self.install_vault()
        self.clone("c")
        self.assertEqual(self.error_code(), "vloop_missing")

    def test_a_vloop_with_the_wrong_contract_counts_as_missing(self):
        self.make_tool("vloop", VLOOP_SCRIPT)
        self.set_canned("vloop", "version", {"name": "agent-verify-loop", "contract": 9})
        self.install_vault()
        self.clone("c")
        self.assertEqual(self.error_code(), "vloop_missing")


class ResolveCloneChoiceTest(ResolveTestCase):
    def setUp(self):
        super().setUp()
        self.install_vloop()
        self.install_vault()
        self.first = self.clone("a/first")
        self.second = self.clone("b/second", url="git@github.com:acme/widgets.git")

    def test_several_matches_are_listed_and_none_is_chosen(self):
        result = self.resolve()
        self.assertEqual((result["clone"], result["mode"], result["reason"]), (None, "visual", "multiple_clones"))
        self.assertEqual([c["path"] for c in result["clones"]], [str(self.first), str(self.second)])
        self.assertEqual(result["vault"], {"initialized": False, "vault_dir": None, "slug": None})
        self.assertEqual([c for c in self.calls("vault") if c[:1] == ["resolve"]], [])

    def test_explicit_clone_from_the_matches(self):
        result = self.resolve(clone=self.second)
        self.assertEqual((result["clone"], result["mode"], result["reason"]), (str(self.second), "local", "ok"))
        self.assertEqual(len(result["clones"]), 2)

    def test_explicit_clone_may_be_a_subdirectory(self):
        sub = self.second / "pkg"
        sub.mkdir()
        self.assertEqual(self.resolve(clone=sub)["clone"], str(self.second))

    def test_explicit_clone_outside_the_search_area_is_accepted_when_its_remote_matches(self):
        outside = self.make_repo("outside", remote_url=GH_REMOTE, parent=self.root)
        result = self.resolve(clone=outside)
        self.assertEqual((result["clone"], result["mode"]), (str(outside), "local"))
        self.assertEqual([c["path"] for c in result["clones"]][-1], str(outside))
        self.assertEqual(len(result["clones"]), 3)

    def test_explicit_clone_with_the_wrong_remote_is_not_used(self):
        wrong = self.make_repo("wrong", remote_url="https://github.com/other/thing.git", parent=self.root)
        result = self.resolve(clone=wrong)
        self.assertEqual((result["clone"], result["mode"], result["reason"]), (None, "visual", "no_clone"))

    def test_explicit_clone_that_is_not_a_repo_is_not_used(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(self.resolve(clone=plain)["reason"], "no_clone")
        self.assertEqual(self.resolve(clone=self.root / "missing")["reason"], "no_clone")

    def test_explicit_clone_with_a_single_match_overrides_nothing_wrong(self):
        second_only = self.make_repo("solo", remote_url=GH_REMOTE, parent=self.root)
        empty = self.work / "empty-parent"
        empty.mkdir()
        result = self.resolve(cwd=empty, clone=second_only)
        self.assertEqual((result["clone"], result["mode"]), (str(second_only), "local"))


class ResolveReadOnlyTest(ResolveTestCase):
    def snapshot(self, repo):
        return (
            self.git(repo, "status", "--porcelain"),
            self.git(repo, "for-each-ref"),
            self.git(repo, "rev-parse", "HEAD"),
            self.git(repo, "worktree", "list"),
        )

    def test_resolve_writes_to_no_repo(self):
        self.install_vloop()
        self.install_vault()
        repos = [self.clone("one"), self.clone("two", url=CC_REMOTE), self.clone("other", url="https://github.com/o/t.git")]
        for repo in repos:
            self.write(repo / "untracked.txt", "x")
        before = [self.snapshot(r) for r in repos]
        git_dirs_before = [sorted(p.name for p in (r / ".git").iterdir()) for r in repos]
        for url in (GH_URL, CC_URL):
            self.resolve(url)
            self.resolve(url, clone=repos[0])
        self.assertEqual([self.snapshot(r) for r in repos], before)
        self.assertEqual([sorted(p.name for p in (r / ".git").iterdir()) for r in repos], git_dirs_before)

    def test_resolve_runs_no_git_write_commands(self):
        self.install_vloop()
        self.install_vault()
        self.clone("one")
        log = self.root / "git-calls.log"
        self.make_tool(
            "git",
            f"""
import subprocess
sys.exit(subprocess.call([{GIT_BIN!r}] + ARGV))
""",
            directory=self.root / "shim",
        )
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(self.root / "shim"), env["PATH"]])
        with mock.patch.dict(os.environ, env, clear=True):
            self.resolve()
        subcommands = {
            argv[argv.index("core.quotePath=false") + 1] for argv in self.calls("git") if "core.quotePath=false" in argv
        }
        self.assertTrue(subcommands)
        self.assertLessEqual(subcommands, {"rev-parse", "remote"})


class ResolveErrorTest(ResolveTestCase):
    def test_bad_url(self):
        self.assertEqual(self.error_code("https://github.com/acme/widgets"), "bad_url")
        self.assertEqual(self.error_code("nonsense"), "bad_url")

    def test_unsupported_host_runs_nothing(self):
        self.assertEqual(self.error_code("https://github.enterprise.example/acme/widgets/pull/7"), "unsupported_host")
        self.assertEqual(self.calls(), [])

    def test_bad_url_runs_nothing(self):
        self.error_code("https://github.com/acme/widgets/issues/7")
        self.assertEqual(self.calls(), [])

    def test_gh_missing(self):
        (self.bin / "gh").unlink()
        self.assertEqual(self.error_code(), "gh_missing")

    def test_gh_auth(self):
        self.set_canned("gh", "stderr", "To get started with GitHub CLI, please run:  gh auth login")
        self.set_canned("gh", "exit", "1")
        self.assertEqual(self.error_code(), "gh_auth")

    def test_github_pr_not_found(self):
        self.set_canned("gh", "stderr", "GraphQL: Could not resolve to a PullRequest with the number of 7.")
        self.set_canned("gh", "exit", "1")
        self.assertEqual(self.error_code(), "pr_not_found")

    def test_github_fetch_failed(self):
        self.set_canned("gh", "stderr", "boom")
        self.set_canned("gh", "exit", "1")
        self.assertEqual(self.error_code(), "fetch_failed")

    def test_aws_missing(self):
        (self.bin / "aws").unlink()
        self.assertEqual(self.error_code(CC_URL), "aws_missing")

    def test_aws_auth(self):
        self.set_canned("aws", "stderr", "An error occurred (ExpiredToken) when calling the GetPullRequest operation")
        self.set_canned("aws", "exit", "255")
        self.assertEqual(self.error_code(CC_URL), "aws_auth")

    def test_codecommit_pr_not_found(self):
        self.set_canned("aws", "stderr", "An error occurred (PullRequestDoesNotExistException) when calling")
        self.set_canned("aws", "exit", "254")
        self.assertEqual(self.error_code(CC_URL), "pr_not_found")

    def test_codecommit_fetch_failed(self):
        self.set_canned("aws", "stdout", {"pullRequest": {"pullRequestTargets": []}})
        self.assertEqual(self.error_code(CC_URL), "fetch_failed")

    def test_vloop_missing_in_local_mode(self):
        self.install_vault()
        self.clone("c")
        self.assertEqual(self.error_code(), "vloop_missing")

    def test_errors_are_reported_before_any_clone_search(self):
        self.install_vloop()
        self.install_vault()
        self.clone("c")
        self.set_canned("gh", "stderr", "boom")
        self.set_canned("gh", "exit", "1")
        self.error_code()
        self.assertEqual(self.calls("vault"), [])
        self.assertEqual(self.calls("vloop"), [])


class ResolveCliTest(ResolveTestCase):
    def test_cli_prints_the_pr_json(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("c")
        result = self.run_cli("resolve", GH_URL, "--cwd", self.work, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = result.json()
        self.assertEqual(list(data), ARGS_KEYS)
        self.assertEqual((data["clone"], data["mode"]), (str(clone), "local"))

    def test_cli_cwd_defaults_to_the_working_directory(self):
        self.install_vloop()
        self.install_vault()
        clone = self.clone("c")
        result = self.run_cli("resolve", GH_URL, cwd=clone)
        self.assertEqual(result.json()["clone"], str(clone))

    def test_cli_clone_flag(self):
        self.install_vloop()
        self.install_vault()
        first = self.clone("a/one")
        self.clone("b/two")
        result = self.run_cli("resolve", GH_URL, "--cwd", self.work, "--clone", first)
        self.assertEqual(result.json()["clone"], str(first))

    def test_cli_reports_errors_as_json_with_exit_2(self):
        result = self.run_cli("resolve", "https://example.com/x/y/pull/1")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.error()["error"], "unsupported_host")
        result = self.run_cli("resolve", "nonsense")
        self.assertEqual((result.returncode, result.error()["error"]), (2, "bad_url"))



if __name__ == "__main__":
    unittest.main()
