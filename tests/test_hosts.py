import os
from unittest import mock

from _base import IsolatedTestCase

from prreviewlib import hosts
from prreviewlib.errors import PrReviewError

BASE = "a" * 40
HEAD = "b" * 40
MERGE_BASE = "c" * 40

GH_PR = {
    "number": 7,
    "title": "Add widgets",
    "body": "Longer description",
    "author": {"login": "alice", "is_bot": False},
    "baseRefName": "main",
    "headRefName": "feature/widgets",
    "baseRefOid": BASE,
    "headRefOid": HEAD,
    "url": "https://github.com/acme/widgets/pull/7",
}

CC_RESPONSE = {
    "pullRequest": {
        "pullRequestId": "12",
        "title": "Widgets via CodeCommit",
        "description": "cc description",
        "authorArn": "arn:aws:sts::111122223333:assumed-role/Developer/bob@example.com",
        "pullRequestStatus": "OPEN",
        "pullRequestTargets": [
            {
                "repositoryName": "widgets",
                "sourceReference": "refs/heads/feature/widgets",
                "destinationReference": "refs/heads/main",
                "sourceCommit": HEAD,
                "destinationCommit": BASE,
                "mergeBase": MERGE_BASE,
                "mergeMetadata": {"isMerged": False},
            }
        ],
    }
}


class GithubPrTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.make_tool("gh")

    def fetch(self, payload=None):
        self.set_canned("gh", "stdout", GH_PR if payload is None else payload)
        return hosts.github_pr("acme", "widgets", 7)

    def test_command_line(self):
        self.fetch()
        self.assertEqual(
            self.calls("gh"),
            [[
                "pr", "view", "7", "--repo", "acme/widgets", "--json",
                "number,title,body,author,baseRefName,headRefName,baseRefOid,headRefOid,url",
            ]],
        )

    def test_field_mapping(self):
        self.assertEqual(
            self.fetch(),
            {
                "url": "https://github.com/acme/widgets/pull/7",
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
            },
        )

    def test_null_author_and_body_become_empty_strings(self):
        meta = self.fetch({**GH_PR, "author": None, "body": None})
        self.assertEqual((meta["author"], meta["description"]), ("", ""))

    def test_missing_shas_are_a_fetch_failure(self):
        for key in ("baseRefOid", "headRefOid", "baseRefName", "headRefName"):
            with self.subTest(missing=key):
                broken = {k: v for k, v in GH_PR.items() if k != key}
                with self.assertRaises(PrReviewError) as ctx:
                    self.fetch(broken)
                self.assertEqual(ctx.exception.code, "fetch_failed")
                self.assertIn(key, ctx.exception.message)

    def test_non_object_document_is_a_fetch_failure(self):
        with self.assertRaises(PrReviewError) as ctx:
            self.fetch([1, 2])
        self.assertEqual(ctx.exception.code, "fetch_failed")

    def test_invalid_json_is_a_fetch_failure(self):
        self.set_canned("gh", "stdout", "not json")
        with self.assertRaises(PrReviewError) as ctx:
            hosts.github_pr("acme", "widgets", 7)
        self.assertEqual(ctx.exception.code, "fetch_failed")

    def test_error_mapping_comes_from_the_shared_runner(self):
        cases = (
            ("To get started with GitHub CLI, please run:  gh auth login", "gh_auth"),
            ("GraphQL: Could not resolve to a PullRequest with the number of 7. (repository.pullRequest)", "pr_not_found"),
            ("boom", "fetch_failed"),
        )
        for stderr, code in cases:
            with self.subTest(code=code):
                self.set_canned("gh", "stderr", stderr)
                self.set_canned("gh", "exit", "1")
                with self.assertRaises(PrReviewError) as ctx:
                    hosts.github_pr("acme", "widgets", 7)
                self.assertEqual(ctx.exception.code, code)

    def test_missing_gh(self):
        (self.bin / "gh").unlink()
        with self.assertRaises(PrReviewError) as ctx:
            hosts.github_pr("acme", "widgets", 7)
        self.assertEqual(ctx.exception.code, "gh_missing")


class CodecommitPrTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.make_tool("aws")

    def fetch(self, payload=None, profile="work", region="eu-west-1"):
        self.set_canned("aws", "stdout", CC_RESPONSE if payload is None else payload)
        return hosts.codecommit_pr(region, profile, 12)

    def test_command_line_with_profile(self):
        self.fetch()
        self.assertEqual(
            self.calls("aws"),
            [[
                "codecommit", "get-pull-request", "--pull-request-id", "12",
                "--output", "json", "--region", "eu-west-1", "--profile", "work",
            ]],
        )

    def test_command_line_without_profile(self):
        self.fetch(profile=None)
        argv = self.calls("aws")[0]
        self.assertNotIn("--profile", argv)
        self.assertEqual(argv[argv.index("--region") + 1], "eu-west-1")

    def test_field_mapping(self):
        self.assertEqual(
            self.fetch(),
            {
                "url": "",
                "title": "Widgets via CodeCommit",
                "description": "cc description",
                "author": "bob@example.com",
                "base_ref": "main",
                "head_ref": "feature/widgets",
                "base_fetch_ref": "refs/heads/main",
                "head_fetch_ref": "refs/heads/feature/widgets",
                "base_sha": BASE,
                "head_sha": HEAD,
                "merge_base": MERGE_BASE,
            },
        )

    def test_only_the_leading_refs_heads_is_stripped(self):
        response = {"pullRequest": {**CC_RESPONSE["pullRequest"]}}
        target = dict(response["pullRequest"]["pullRequestTargets"][0])
        target["sourceReference"] = "refs/heads/refs/heads/odd"
        response["pullRequest"]["pullRequestTargets"] = [target]
        meta = self.fetch(response)
        self.assertEqual(meta["head_ref"], "refs/heads/odd")
        self.assertEqual(meta["head_fetch_ref"], "refs/heads/refs/heads/odd")

    def test_optional_fields_may_be_absent(self):
        response = {"pullRequest": {"pullRequestTargets": [dict(CC_RESPONSE["pullRequest"]["pullRequestTargets"][0])]}}
        del response["pullRequest"]["pullRequestTargets"][0]["mergeBase"]
        meta = self.fetch(response)
        self.assertEqual((meta["title"], meta["description"], meta["author"]), ("", "", ""))
        self.assertIsNone(meta["merge_base"])

    def test_only_the_first_target_is_used(self):
        second = {**CC_RESPONSE["pullRequest"]["pullRequestTargets"][0], "sourceCommit": "d" * 40}
        response = {"pullRequest": {**CC_RESPONSE["pullRequest"], "pullRequestTargets": [
            CC_RESPONSE["pullRequest"]["pullRequestTargets"][0], second]}}
        self.assertEqual(self.fetch(response)["head_sha"], HEAD)

    def test_no_targets_or_missing_commits_are_a_fetch_failure(self):
        bare = {"pullRequest": {**CC_RESPONSE["pullRequest"], "pullRequestTargets": []}}
        no_commit_target = {k: v for k, v in CC_RESPONSE["pullRequest"]["pullRequestTargets"][0].items() if k != "sourceCommit"}
        for name, payload in (
            ("no targets", bare),
            ("empty object", {}),
            ("no pullRequest", {"other": 1}),
            ("missing sourceCommit", {"pullRequest": {**CC_RESPONSE["pullRequest"], "pullRequestTargets": [no_commit_target]}}),
        ):
            with self.subTest(case=name):
                with self.assertRaises(PrReviewError) as ctx:
                    self.fetch(payload)
                self.assertEqual(ctx.exception.code, "fetch_failed")

    def test_error_mapping_comes_from_the_shared_runner(self):
        cases = (
            ("An error occurred (PullRequestDoesNotExistException) when calling the GetPullRequest operation", "pr_not_found"),
            ("An error occurred (ExpiredToken) when calling the GetPullRequest operation", "aws_auth"),
            ("Error loading SSO Token: Token for x does not exist", "aws_auth"),
            ("something else broke", "fetch_failed"),
        )
        for stderr, code in cases:
            with self.subTest(code=code, stderr=stderr):
                self.set_canned("aws", "stderr", stderr)
                self.set_canned("aws", "exit", "255")
                with self.assertRaises(PrReviewError) as ctx:
                    hosts.codecommit_pr("eu-west-1", "work", 12)
                self.assertEqual(ctx.exception.code, code)

    def test_aws_auth_message_names_the_profile(self):
        self.set_canned("aws", "stderr", "ExpiredToken")
        self.set_canned("aws", "exit", "255")
        with self.assertRaises(PrReviewError) as ctx:
            hosts.codecommit_pr("eu-west-1", "work", 12)
        self.assertIn("aws sso login --profile work", ctx.exception.message)

    def test_missing_aws(self):
        (self.bin / "aws").unlink()
        with self.assertRaises(PrReviewError) as ctx:
            hosts.codecommit_pr("eu-west-1", None, 12)
        self.assertEqual(ctx.exception.code, "aws_missing")


class SmallHelpersTest(IsolatedTestCase):
    def test_author_from_arn(self):
        self.assertEqual(hosts.author_from_arn("arn:aws:iam::111122223333:user/division/carol"), "carol")
        self.assertEqual(hosts.author_from_arn("arn:aws:iam::111122223333:user/dave"), "dave")
        self.assertEqual(hosts.author_from_arn("arn:aws:iam::111122223333:root"), "root")
        self.assertEqual(hosts.author_from_arn(""), "")
        self.assertEqual(hosts.author_from_arn(None), "")

    def test_strip_heads(self):
        self.assertEqual(hosts.strip_heads("refs/heads/feature/x"), "feature/x")
        self.assertEqual(hosts.strip_heads("main"), "main")
        self.assertEqual(hosts.strip_heads("refs/tags/v1"), "refs/tags/v1")

    def test_aws_profile_precedence(self):
        self.assertIsNone(hosts.aws_profile())
        with mock.patch.dict(os.environ, {"AWS_PROFILE": "ambient"}):
            self.assertEqual(hosts.aws_profile(), "ambient")
            with mock.patch.dict(os.environ, {"AGENT_PR_REVIEW_AWS_PROFILE": "explicit"}):
                self.assertEqual(hosts.aws_profile(), "explicit")
            with mock.patch.dict(os.environ, {"AGENT_PR_REVIEW_AWS_PROFILE": "  "}):
                self.assertEqual(hosts.aws_profile(), "ambient")
