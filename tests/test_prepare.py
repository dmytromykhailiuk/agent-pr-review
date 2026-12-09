import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
from argparse import Namespace
from pathlib import Path

from _base import GIT_BIN, IsolatedTestCase

from prreviewlib import prepare, util
from prreviewlib.errors import PrReviewError

FAKE_VAULT = """
if ARGV[:1] == ["guardrails"]:
    emit("guardrails")
elif ARGV[:1] == ["covering"]:
    emit("covering")
sys.exit(int(canned("exit", "0")))
"""

FAKE_AWS = """
if "get-differences" in ARGV:
    emit("differences")
    sys.exit(0)
if "get-blob" in ARGV:
    blob = ARGV[ARGV.index("--blob-id") + 1]
    sys.stdout.write(json.dumps({"content": canned("blob-" + blob, "")}))
    sys.exit(0)
fail("unexpected aws call", 3)
"""

GUARDRAILS = {"contract": 2, "conventions": [{"rule": "must use x", "level": "must"}]}
COVERING = [{"link": "[[features/app]]", "title": "App", "summary": "s", "type": "feature", "stale": False}]


class PrepareBase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.origin = self.work / "origin.git"
        seed = self.make_repo("seed", files={"app.py": "".join(f"v{i}\n" for i in range(10)), "keep.txt": "k\n"})
        self.git(self.work, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(seed, "remote", "add", "origin", str(self.origin))
        self.git(seed, "push", "-q", "origin", "main")
        self.fork_point = self.git(seed, "rev-parse", "HEAD").strip()
        self.git(seed, "checkout", "-q", "-b", "feature")
        self.head = self.commit_files(seed, {"app.py": "".join(f"v{i}\n" if i != 4 else "changed\n" for i in range(10)),
                                             "new dir/new.txt": "new\n", "keep.txt": None}, "pr change")
        self.git(seed, "push", "-q", "origin", "feature:refs/pull/7/head")
        self.git(seed, "checkout", "-q", "main")
        self.base = self.commit_files(seed, {"other.txt": "base moved on\n"}, "main moves")
        self.git(seed, "push", "-q", "origin", "main")
        parent = self.work / "projects" / "team" / "group"
        parent.mkdir(parents=True)
        self.git(parent, "clone", "-q", "--no-local", str(self.origin), "my-clone")
        self.clone = Path(os.path.realpath(parent / "my-clone"))
        self.git(self.clone, "fetch", "-q", "origin", "main")
        self.git(self.clone, "reset", "-q", "--hard", self.fork_point)
        self.write(self.clone / "app.py", "dirty\n")
        self.write(self.clone / "untracked.txt", "u\n")
        self.vault = self.make_tool("vault", FAKE_VAULT)
        self.set_canned("vault", "guardrails", json.dumps(GUARDRAILS))
        self.set_canned("vault", "covering", json.dumps(COVERING))

    def pr(self, **over):
        pr = {
            "contract": 1, "url": "https://github.com/me/proj/pull/7", "host": "github", "owner": "me", "repo": "proj",
            "id": 7, "region": None, "aws_profile": None, "title": "Change app", "description": "Why it changes.",
            "author": "me", "base_ref": "main", "head_ref": "feature", "base_fetch_ref": "main",
            "head_fetch_ref": "pull/7/head", "base_sha": self.base, "head_sha": self.head, "merge_base": None,
            "clones": [{"path": str(self.clone), "remote": "origin", "remote_url": str(self.origin)}],
            "clone": str(self.clone), "vault": {"initialized": True, "vault_dir": str(self.root / "v"), "slug": "proj"},
            "mode": "local", "reason": "ok", "tools": {"vloop": "/x/vloop", "vault": str(self.vault)},
        }
        pr.update(over)
        return pr

    def pr_file(self, pr):
        return self.write(self.root / "pr.json", json.dumps(pr))

    def prepare(self, pr):
        return prepare.cmd_prepare(Namespace(pr_file=str(self.pr_file(pr)), json=True))

    def quiet_git(self, cwd, *args):
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
        return subprocess.run([GIT_BIN, "-C", str(cwd), *args], capture_output=True, text=True, env=env).stdout

    def snapshot(self):
        files = {}
        for path in sorted(self.clone.rglob("*")):
            if ".git" in path.relative_to(self.clone).parts or not path.is_file():
                continue
            files[str(path.relative_to(self.clone))] = hashlib.sha256(path.read_bytes()).hexdigest()
        return {
            "index": hashlib.sha256((self.clone / ".git" / "index").read_bytes()).hexdigest(),
            "status": self.quiet_git(self.clone, "status", "--porcelain=v2", "--branch"),
            "head": self.quiet_git(self.clone, "rev-parse", "HEAD"),
            "symbolic": self.quiet_git(self.clone, "symbolic-ref", "-q", "HEAD"),
            "branches": self.quiet_git(self.clone, "for-each-ref", "refs/heads", "refs/tags", "refs/stash"),
            "stash": self.quiet_git(self.clone, "stash", "list"),
            "files": files,
        }

    def workdirs(self):
        root = self.tmp / "agent-pr-review"
        return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


class LocalModeTest(PrepareBase):
    def test_local_mode_fetches_into_a_detached_worktree_and_leaves_the_checkout_alone(self):
        before = self.snapshot()
        self.assertNotEqual(self.quiet_git(self.clone, "cat-file", "-t", self.head).strip(), "commit")
        out = self.prepare(self.pr())
        workdir = Path(out["workdir"])
        wt = Path(out["worktree"])
        merge_base = self.git(self.clone, "merge-base", self.base, self.head).strip()
        self.assertEqual(merge_base, self.fork_point)
        self.assertEqual(workdir.parent, Path(os.path.realpath(self.tmp)) / "agent-pr-review")
        self.assertTrue(workdir.name.startswith("proj-7-"))
        self.assertEqual(stat.S_IMODE(workdir.stat().st_mode), 0o700)
        self.assertEqual(out["mode"], "local")
        self.assertEqual(out["vloop_target"], f"{merge_base}..{self.head}")
        self.assertEqual(wt, workdir / "wt")
        self.assertEqual(self.git(wt, "rev-parse", "HEAD").strip(), self.head)
        self.assertEqual(self.git(wt, "symbolic-ref", "-q", "HEAD", check=False), "")
        patch = (workdir / "diff.patch").read_text(encoding="utf-8")
        self.assertEqual(patch, util.run_git(wt, ["diff", *util.DIFF_FLAGS, merge_base, self.head]))
        self.assertIn("diff --git a/app.py b/app.py", patch)
        self.assertEqual((out["files"], out["additions"], out["deletions"]), (3, 2, 2))
        self.assertEqual(out["patch"], str(workdir / "diff.patch"))
        brief = Path(out["brief_file"]).read_text(encoding="utf-8")
        for text in ("## Context", "Change app", "https://github.com/me/proj/pull/7", "Why it changes.",
                     "## Out of scope", "Anything not in this pull request."):
            self.assertIn(text, brief)
        stored = json.loads((workdir / "pr.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["merge_base"], merge_base)
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text()), GUARDRAILS)
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text()), COVERING)
        guard, cover = self.calls("vault")
        self.assertEqual(guard[:7], ["guardrails", "--cwd", str(wt), "--format", "json", "--budget", "6000"])
        self.assertEqual(sorted(guard[guard.index("--paths") + 1:]), ["app.py", "keep.txt", "new dir/new.txt"])
        self.assertEqual(cover[:5], ["covering", "--cwd", str(wt), "--format", "json"])
        self.assertNotIn("--paths", cover)
        self.assertEqual(sorted(cover[cover.index("--") + 1:]), ["app.py", "keep.txt", "new dir/new.txt"])
        self.assertEqual(self.snapshot(), before)

    def test_empty_vault_output_stores_defaults(self):
        self.set_canned("vault", "guardrails", "")
        self.set_canned("vault", "covering", "")
        out = self.prepare(self.pr())
        workdir = Path(out["workdir"])
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text()), {})
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text()), [])
        self.assertNotIn("warnings", out)

    def test_vault_failure_is_a_warning_with_default_files(self):
        self.set_canned("vault", "exit", "2")
        out = self.prepare(self.pr())
        self.assertEqual(len(out["warnings"]), 2)
        self.assertEqual(json.loads((Path(out["workdir"]) / "vault" / "covering.json").read_text()), [])

    def test_vault_calls_are_skipped_when_no_path_changed(self):
        seed = self.work / "seed"
        self.git(seed, "checkout", "-q", self.fork_point)
        self.git(seed, "commit", "-q", "--allow-empty", "-m", "empty")
        empty = self.git(seed, "rev-parse", "HEAD").strip()
        self.git(seed, "push", "-q", "origin", f"{empty}:refs/pull/8/head")
        out = self.prepare(self.pr(head_sha=empty, head_fetch_ref="pull/8/head", id=8))
        workdir = Path(out["workdir"])
        self.assertEqual(self.calls("vault"), [])
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text()), {})
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text()), [])
        self.assertEqual((out["files"], (workdir / "diff.patch").read_text()), (0, ""))

    def test_codecommit_fetches_full_refs_and_uses_the_given_merge_base(self):
        self.git(self.work / "seed", "push", "-q", "origin", f"{self.head}:refs/heads/feature")
        pr = self.pr(host="codecommit", owner=None, region="eu-west-1", base_fetch_ref="refs/heads/main",
                     head_fetch_ref="refs/heads/feature", merge_base=self.fork_point)
        before = self.snapshot()
        out = self.prepare(pr)
        self.assertEqual(out["vloop_target"], f"{self.fork_point}..{self.head}")
        self.assertEqual(self.git(Path(out["worktree"]), "rev-parse", "HEAD").strip(), self.head)
        self.assertEqual(self.snapshot(), before)

    def test_uses_the_remote_of_the_chosen_clone(self):
        self.git(self.clone, "remote", "rename", "origin", "upstream")
        before = self.snapshot()
        pr = self.pr(clones=[{"path": str(self.clone), "remote": "upstream", "remote_url": str(self.origin)}])
        out = self.prepare(pr)
        self.assertEqual(self.git(Path(out["worktree"]), "rev-parse", "HEAD").strip(), self.head)
        self.assertEqual(self.snapshot(), before)

    def test_failed_fetch_reports_fetch_failed_with_hint_and_leaves_nothing(self):
        before = self.snapshot()
        with self.assertRaises(PrReviewError) as cm:
            self.prepare(self.pr(head_fetch_ref="pull/99/head"))
        self.assertEqual(cm.exception.code, "fetch_failed")
        self.assertIn("agent-worktree", cm.exception.message)
        self.assertIn("/finish-task", cm.exception.message)
        self.assertEqual(self.workdirs(), [])
        self.assertEqual(self.snapshot(), before)

    def test_missing_head_sha_reports_sha_missing(self):
        with self.assertRaises(PrReviewError) as cm:
            self.prepare(self.pr(head_sha="d" * 40))
        self.assertEqual(cm.exception.code, "sha_missing")
        self.assertEqual(self.workdirs(), [])
        self.assertEqual(self.git(self.clone, "worktree", "list").count("\n"), 1)

    def test_missing_merge_base_reports_sha_missing(self):
        with self.assertRaises(PrReviewError) as cm:
            self.prepare(self.pr(merge_base="e" * 40))
        self.assertEqual(cm.exception.code, "sha_missing")

    def test_bad_pr_file(self):
        bad = self.write(self.root / "bad.json", "{not json")
        with self.assertRaises(PrReviewError) as cm:
            prepare.cmd_prepare(Namespace(pr_file=str(bad), json=True))
        self.assertEqual(cm.exception.code, "workdir_missing")


class CleanupTest(PrepareBase):
    def cleanup(self, workdir):
        return prepare.cmd_cleanup(Namespace(workdir=str(workdir), json=True))

    def test_cleanup_removes_worktree_and_workdir_and_is_idempotent(self):
        before = self.snapshot()
        out = self.prepare(self.pr())
        wt = os.path.realpath(out["worktree"])
        self.assertIn(wt, self.git(self.clone, "worktree", "list"))
        self.assertEqual(self.cleanup(out["workdir"]), {"removed_worktree": True, "removed_workdir": True})
        self.assertNotIn(wt, self.git(self.clone, "worktree", "list"))
        self.assertFalse(Path(out["workdir"]).exists())
        self.assertEqual(self.cleanup(out["workdir"]), {"removed_worktree": False, "removed_workdir": False})
        self.assertEqual(self.snapshot(), before)

    def test_cleanup_after_the_worktree_dir_vanished(self):
        out = self.prepare(self.pr())
        shutil.rmtree(out["worktree"])
        self.assertEqual(self.cleanup(out["workdir"])["removed_workdir"], True)
        self.assertNotIn(os.path.realpath(out["worktree"]), self.git(self.clone, "worktree", "list"))

    def test_cleanup_refuses_a_directory_that_is_not_a_workdir(self):
        victim = self.work / "precious"
        self.write(victim / "data.txt", "keep\n")
        with self.assertRaises(PrReviewError) as cm:
            self.cleanup(victim)
        self.assertEqual(cm.exception.code, "workdir_missing")
        self.assertTrue((victim / "data.txt").exists())

    def test_cleanup_cli(self):
        out = self.prepare(self.pr())
        res = self.run_cli("cleanup", "--workdir", out["workdir"], "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.json(), {"removed_worktree": True, "removed_workdir": True})
        res = self.run_cli("cleanup", "--workdir", out["workdir"], "--json")
        self.assertEqual(res.returncode, 0, res.stderr)


class VisualModeTest(PrepareBase):
    def setUp(self):
        super().setUp()
        self.make_tool("aws", FAKE_AWS)
        self.set_canned("aws", "differences", json.dumps({"differences": [
            {"changeType": "M", "beforeBlob": {"blobId": "o1", "path": "app.py", "mode": "100644"},
             "afterBlob": {"blobId": "n1", "path": "app.py", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n2", "path": "../evil", "mode": "100644"}},
        ]}))
        for blob, text in (("o1", "a\nb\n"), ("n1", "a\nc\n"), ("n2", "evil\n")):
            self.set_canned("aws", f"blob-{blob}", base64.b64encode(text.encode()).decode())
        self.make_tool("git")

    def visual_pr(self):
        return self.pr(host="codecommit", owner=None, region="eu-west-1", aws_profile="dev", mode="visual",
                       reason="no_vault", merge_base=self.fork_point,
                       vault={"initialized": False, "vault_dir": None, "slug": None})

    def test_visual_mode_builds_the_remote_diff_without_git_or_vault(self):
        before = self.snapshot()
        res = self.run_cli("prepare", "--pr-file", self.pr_file(self.visual_pr()), "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.json()
        workdir = Path(out["workdir"])
        self.assertEqual(out["mode"], "visual")
        for key in ("worktree", "vloop_target", "brief_file"):
            self.assertNotIn(key, out)
        self.assertEqual((out["files"], out["additions"], out["deletions"]), (2, 2, 1))
        patch = (workdir / "diff.patch").read_text(encoding="utf-8")
        self.assertIn("diff --git a/app.py b/app.py", patch)
        self.assertEqual((workdir / "head" / "app.py").read_text(encoding="utf-8"), "a\nc\n")
        self.assertFalse((self.tmp / "agent-pr-review" / "evil").exists())
        self.assertFalse((workdir / "evil").exists())
        self.assertEqual(out["unsafe_paths"], ["../evil"])
        self.assertFalse((workdir / "wt").exists())
        self.assertFalse((workdir / "vault").exists())
        self.assertEqual(self.calls("git"), [])
        self.assertEqual(self.calls("vault"), [])
        self.assertEqual(self.snapshot(), before)
        res = self.run_cli("cleanup", "--workdir", out["workdir"], "--json")
        self.assertEqual(res.json(), {"removed_worktree": False, "removed_workdir": True})
        self.assertEqual(self.calls("git"), [])
