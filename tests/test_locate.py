import os
from pathlib import Path

from _base import IsolatedTestCase

from prreviewlib import locate

GH_PR = {"host": "github", "owner": "acme", "repo": "widgets", "id": 7, "region": None}
CC_PR = {"host": "codecommit", "owner": None, "repo": "widgets", "id": 12, "region": "eu-west-1"}
GH_URL = "https://github.com/acme/widgets.git"
CC_URL = "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/widgets"


class NormalizeRemoteTest(IsolatedTestCase):
    def test_github_forms(self):
        expected = {"host": "github", "owner": "acme", "repo": "widgets", "region": None}
        for url in (
            "https://github.com/acme/widgets",
            "https://github.com/acme/widgets.git",
            "https://github.com/acme/widgets/",
            "https://github.com/acme/widgets.git/",
            "http://github.com/acme/widgets.git",
            "https://user:token@github.com/acme/widgets.git",
            "https://www.github.com/acme/widgets.git",
            "git@github.com:acme/widgets.git",
            "git@github.com:acme/widgets",
            "ssh://git@github.com/acme/widgets.git",
            "ssh://git@github.com:22/acme/widgets.git",
            "git://github.com/acme/widgets.git",
            "  https://github.com/acme/widgets.git\n",
        ):
            with self.subTest(url=url):
                self.assertEqual(locate.normalize_remote(url), expected)

    def test_github_keeps_case_for_display_but_matches_case_insensitively(self):
        info = locate.normalize_remote("git@github.com:Acme/Widgets.git")
        self.assertEqual((info["owner"], info["repo"]), ("Acme", "Widgets"))
        self.assertTrue(locate.remote_matches("git@github.com:Acme/Widgets.git", GH_PR))

    def test_codecommit_forms(self):
        for url, region in (
            ("https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/widgets", "eu-west-1"),
            ("https://user@git-codecommit.eu-west-1.amazonaws.com/v1/repos/widgets/", "eu-west-1"),
            ("ssh://git-codecommit.us-east-2.amazonaws.com/v1/repos/widgets", "us-east-2"),
            ("ssh://APKAEXAMPLE@git-codecommit.us-east-2.amazonaws.com/v1/repos/widgets", "us-east-2"),
            ("https://git-codecommit-fips.us-east-1.amazonaws.com/v1/repos/widgets", "us-east-1"),
            ("https://git-codecommit.cn-north-1.amazonaws.com.cn/v1/repos/widgets", "cn-north-1"),
            ("codecommit::eu-west-1://widgets", "eu-west-1"),
            ("codecommit::eu-west-1://prof@widgets", "eu-west-1"),
            ("codecommit://prof@widgets", None),
            ("codecommit://widgets", None),
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    locate.normalize_remote(url),
                    {"host": "codecommit", "owner": None, "repo": "widgets", "region": region},
                )

    def test_unrecognised_remotes(self):
        for url in (
            "",
            None,
            "   ",
            "/some/local/path",
            "../relative/path",
            "https://gitlab.com/acme/widgets.git",
            "git@gitlab.com:acme/widgets.git",
            "https://github.enterprise.example/acme/widgets.git",
            "https://github.com/acme",
            "https://github.com/acme/widgets/extra",
            "https://github.com/",
            "https://git-codecommit.eu-west-1.amazonaws.com/widgets",
            "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/",
            "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/a/b",
            "https://example.com/v1/repos/widgets",
        ):
            with self.subTest(url=url):
                self.assertIsNone(locate.normalize_remote(url))


class RemoteMatchesTest(IsolatedTestCase):
    def test_github_requires_owner_and_repo(self):
        self.assertTrue(locate.remote_matches("https://github.com/ACME/Widgets.git", GH_PR))
        self.assertFalse(locate.remote_matches("https://github.com/other/widgets.git", GH_PR))
        self.assertFalse(locate.remote_matches("https://github.com/acme/other.git", GH_PR))

    def test_hosts_do_not_cross_match(self):
        self.assertFalse(locate.remote_matches(CC_URL, GH_PR))
        self.assertFalse(locate.remote_matches(GH_URL, CC_PR))

    def test_codecommit_repo_name_is_case_sensitive(self):
        self.assertTrue(locate.remote_matches(CC_URL, CC_PR))
        self.assertFalse(locate.remote_matches(CC_URL.replace("widgets", "Widgets"), CC_PR))

    def test_codecommit_region_must_agree_when_both_are_known(self):
        self.assertFalse(locate.remote_matches(CC_URL.replace("eu-west-1", "us-east-1"), CC_PR))
        self.assertTrue(locate.remote_matches("codecommit://prof@widgets", CC_PR))
        self.assertTrue(locate.remote_matches("codecommit::eu-west-1://widgets", CC_PR))
        self.assertFalse(locate.remote_matches("codecommit::us-east-1://widgets", CC_PR))

    def test_garbage_never_matches(self):
        self.assertFalse(locate.remote_matches("", GH_PR))
        self.assertFalse(locate.remote_matches("not a url", CC_PR))


class RootsFromEnvTest(IsolatedTestCase):
    def test_splits_on_pathsep_and_drops_empty_entries(self):
        env = {"AGENT_PR_REVIEW_ROOTS": os.pathsep.join(["/a/b", "", "  ", "/c"])}
        self.assertEqual(locate.roots_from_env(env), ["/a/b", "/c"])

    def test_expands_user(self):
        env = {"AGENT_PR_REVIEW_ROOTS": "~/projects"}
        self.assertEqual(locate.roots_from_env(env), [os.path.expanduser("~/projects")])

    def test_unset_is_empty(self):
        self.assertEqual(locate.roots_from_env({}), [])

    def test_reads_the_process_environment_by_default(self):
        os.environ["AGENT_PR_REVIEW_ROOTS"] = "/x:/y"
        self.assertEqual(locate.roots_from_env(), ["/x", "/y"])


class FindClonesTest(IsolatedTestCase):
    def clone(self, relpath, url=GH_URL, **kwargs):
        parent = self.work / Path(relpath).parent
        parent.mkdir(parents=True, exist_ok=True)
        return self.make_repo(Path(relpath).name, remote_url=url, parent=parent, **kwargs)

    def paths(self, clones):
        return [c["path"] for c in clones]

    def test_cwd_is_the_repo_root(self):
        repo = self.clone("anything")
        clones = locate.find_clones(GH_PR, repo)
        self.assertEqual(
            clones, [{"path": str(repo), "remote": "origin", "remote_url": GH_URL}]
        )

    def test_cwd_is_a_subdirectory_of_the_repo(self):
        repo = self.clone("anything")
        sub = repo / "src" / "deep"
        sub.mkdir(parents=True)
        self.assertEqual(self.paths(locate.find_clones(GH_PR, sub)), [str(repo)])

    def test_cwd_inside_a_repo_with_another_remote_does_not_walk_its_subtree(self):
        outer = self.clone("outer", url="https://github.com/other/thing.git")
        self.make_repo("nested", remote_url=GH_URL, parent=outer)
        self.assertEqual(locate.find_clones(GH_PR, outer), [])

    def test_parent_cwd_finds_clone_three_levels_deep_with_a_different_dir_name(self):
        repo = self.clone("projects/copy_ravin_monoripo/ravin-monorepo", url=CC_URL)
        self.assertEqual(self.paths(locate.find_clones(CC_PR, self.work)), [str(repo)])

    def test_depth_four_is_found_and_depth_five_is_not(self):
        deep4 = self.clone("a/b/c/d", url=GH_URL)
        self.clone("e/f/g/h/i", url="https://github.com/other/thing.git")
        self.assertEqual(self.paths(locate.find_clones(GH_PR, self.work)), [str(deep4)])
        self.clone("j/k/l/m/n", url=GH_URL)
        self.assertEqual(self.paths(locate.find_clones(GH_PR, self.work)), [str(deep4)])

    def test_skipped_directories_are_not_searched(self):
        keep = self.clone("keep/widgets")
        for name in ("node_modules", ".worktrees", ".agent-session", "dist", "build", ".venv", "venv"):
            self.clone(f"{name}/widgets")
        self.assertEqual(self.paths(locate.find_clones(GH_PR, self.work)), [str(keep)])

    def test_repos_nested_inside_a_found_repo_are_not_descended_into(self):
        repo = self.clone("outer")
        self.make_repo("inner", remote_url=GH_URL, parent=repo)
        self.assertEqual(self.paths(locate.find_clones(GH_PR, self.work)), [str(repo)])

    def test_repos_without_a_matching_remote_are_ignored(self):
        self.clone("one", url="https://github.com/other/widgets.git")
        self.clone("two", url=None)
        self.clone("three", url=CC_URL)
        self.assertEqual(locate.find_clones(GH_PR, self.work), [])

    def test_extra_roots_are_searched(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        repo = self.make_repo("clone", remote_url=GH_URL, parent=elsewhere)
        empty = self.work / "empty"
        empty.mkdir()
        self.assertEqual(self.paths(locate.find_clones(GH_PR, empty, [elsewhere])), [str(repo)])

    def test_a_root_that_is_itself_a_repo_is_found(self):
        repo = self.make_repo("rootrepo", remote_url=GH_URL, parent=self.root)
        empty = self.work / "empty"
        empty.mkdir()
        self.assertEqual(self.paths(locate.find_clones(GH_PR, empty, [repo])), [str(repo)])

    def test_roots_and_cwd_both_contribute_and_duplicates_collapse(self):
        first = self.clone("first")
        other_root = self.root / "other"
        other_root.mkdir()
        second = self.make_repo("second", remote_url=GH_URL, parent=other_root)
        clones = locate.find_clones(GH_PR, self.work, [other_root, self.work])
        self.assertEqual(sorted(self.paths(clones)), sorted([str(first), str(second)]))

    def test_a_missing_cwd_or_root_is_tolerated(self):
        self.assertEqual(locate.find_clones(GH_PR, self.root / "nope", [self.root / "also-nope"]), [])
        self.assertEqual(locate.find_clones(GH_PR, None, []), [])

    def test_linked_worktrees_do_not_count_as_extra_clones(self):
        repo = self.clone("main-checkout")
        self.git(repo, "worktree", "add", "-q", "--detach", str(self.work / "linked"))
        self.assertEqual(len(locate.find_clones(GH_PR, self.work)), 1)

    def test_cwd_inside_a_linked_worktree_reports_that_worktree(self):
        repo = self.clone("main-checkout")
        linked = self.work / "linked"
        self.git(repo, "worktree", "add", "-q", "--detach", str(linked))
        clones = locate.find_clones(GH_PR, linked)
        self.assertEqual(self.paths(clones), [os.path.realpath(linked)])

    def test_origin_is_preferred_among_matching_remotes(self):
        repo = self.clone("multi")
        self.git(repo, "remote", "add", "alpha", "git@github.com:acme/widgets.git")
        clones = locate.find_clones(GH_PR, repo)
        self.assertEqual(clones[0]["remote"], "origin")
        self.git(repo, "remote", "remove", "origin")
        clones = locate.find_clones(GH_PR, repo)
        self.assertEqual(clones[0]["remote"], "alpha")
        self.assertEqual(clones[0]["remote_url"], "git@github.com:acme/widgets.git")

    def test_matches_every_supported_remote_form_in_real_repos(self):
        forms = {
            "gh-https": (GH_PR, "https://github.com/Acme/Widgets.git"),
            "gh-ssh": (GH_PR, "git@github.com:acme/widgets.git"),
            "cc-https": (CC_PR, CC_URL),
            "cc-ssh": (CC_PR, "ssh://git-codecommit.eu-west-1.amazonaws.com/v1/repos/widgets"),
            "cc-short": (CC_PR, "codecommit::eu-west-1://prof@widgets"),
        }
        for name, (pr, url) in forms.items():
            with self.subTest(form=name):
                repo = self.clone(f"forms/{name}", url=url)
                self.assertIn(str(repo), self.paths(locate.find_clones(pr, repo)))

    def test_clone_at_resolves_a_subdirectory_to_its_toplevel(self):
        repo = self.clone("anything")
        sub = repo / "pkg"
        sub.mkdir()
        self.assertEqual(locate.clone_at(sub, GH_PR)["path"], str(repo))
        self.assertIsNone(locate.clone_at(sub, CC_PR))
        self.assertIsNone(locate.clone_at(self.root / "nope", GH_PR))
        plain = self.work / "plain"
        plain.mkdir()
        self.assertIsNone(locate.clone_at(plain, GH_PR))

    def test_searching_changes_nothing_in_the_repos(self):
        repo = self.clone("anything")
        before = (self.git(repo, "status", "--porcelain"), self.git(repo, "for-each-ref"))
        locate.find_clones(GH_PR, self.work)
        after = (self.git(repo, "status", "--porcelain"), self.git(repo, "for-each-ref"))
        self.assertEqual(before, after)
