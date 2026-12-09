import os
import time
from argparse import Namespace
from unittest import mock

from tests._base import IsolatedTestCase
from prreviewlib import prune

TAG = '<meta name="generator" content="agent-pr-review">'
DAY = 86400


def ns(**kw):
    base = dict(auto=False, all=False, older_than_days=None, pr_url=None, keep=None, out=None, dry_run=False)
    base.update(kw)
    return Namespace(**base)


class PruneTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "out"
        self.out.mkdir()
        self.env_patch = {"AGENT_PR_REVIEW_OUT": str(self.out)}
        os.environ.update(self.env_patch)

    def review(self, name, age_days=0, body=None):
        p = self.write(self.out / name, body if body is not None else f"<html><head>{TAG}</head></html>")
        t = time.time() - age_days * DAY
        os.utime(p, (t, t))
        return p

    def run_prune(self, **kw):
        return prune.cmd_prune(ns(**kw))

    def test_all(self):
        a = self.review("r-pr-1-abcdef0.html", 1)
        b = self.review("r-pr-2-abcdef1.html", 0)
        res = self.run_prune(all=True)
        self.assertEqual(sorted(res["removed"]), sorted([str(a), str(b)]))
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(res["out_dir"], str(self.out))
        self.assertFalse(res["dry_run"])

    def test_older_than_days(self):
        old = self.review("r-pr-1-abcdef0.html", 10)
        new = self.review("r-pr-2-abcdef1.html", 2)
        res = self.run_prune(older_than_days=7)
        self.assertEqual(res["removed"], [str(old)])
        self.assertEqual(res["kept"], 1)
        self.assertTrue(new.exists())

    def test_older_than_zero_removes_all(self):
        self.review("r-pr-1-abcdef0.html", 0)
        self.assertEqual(len(self.run_prune(older_than_days=0)["removed"]), 1)

    def test_negative_days_rejected(self):
        with self.assertRaises(SystemExit):
            self.run_prune(older_than_days=-1)

    def test_auto_default_14(self):
        old = self.review("r-pr-1-abcdef0.html", 15)
        new = self.review("r-pr-2-abcdef1.html", 13)
        res = self.run_prune(auto=True)
        self.assertEqual(res["removed"], [str(old)])
        self.assertTrue(new.exists())

    def test_auto_override(self):
        os.environ["AGENT_PR_REVIEW_KEEP_DAYS"] = "3"
        old = self.review("r-pr-1-abcdef0.html", 4)
        new = self.review("r-pr-2-abcdef1.html", 2)
        res = self.run_prune(auto=True)
        self.assertEqual(res["removed"], [str(old)])
        self.assertTrue(new.exists())

    def test_auto_zero_disables(self):
        os.environ["AGENT_PR_REVIEW_KEEP_DAYS"] = "0"
        old = self.review("r-pr-1-abcdef0.html", 100)
        res = self.run_prune(auto=True)
        self.assertEqual(res["removed"], [])
        self.assertTrue(old.exists())

    def test_keep_path(self):
        a = self.review("r-pr-1-abcdef0.html", 30)
        b = self.review("r-pr-2-abcdef1.html", 30)
        res = self.run_prune(all=True, keep=str(a))
        self.assertEqual(res["removed"], [str(b)])
        self.assertTrue(a.exists())
        self.assertEqual(res["kept"], 1)

    def test_dry_run(self):
        a = self.review("r-pr-1-abcdef0.html", 30)
        res = self.run_prune(all=True, dry_run=True)
        self.assertEqual(res["removed"], [str(a)])
        self.assertTrue(res["dry_run"])
        self.assertTrue(a.exists())

    def test_foreign_files_are_kept(self):
        self.review("notes.html", 30)
        self.review("r-pr-1-abcdef0.html", 30, body="<html><head></head></html>")
        self.review("r-pr-2-ABCDEF0.html", 30)
        late = self.review("r-pr-3-abcdef0.html", 30, body="x" * 5000 + TAG)
        sub = self.out / "sub"
        sub.mkdir()
        self.write(sub / "r-pr-1-abcdef0.html", TAG)
        target = self.write(self.root / "elsewhere" / "r-pr-9-abcdef0.html", TAG)
        os.symlink(target, self.out / "r-pr-9-abcdef0.html")
        res = self.run_prune(all=True)
        self.assertEqual(res["removed"], [])
        self.assertTrue(late.exists() and target.exists())
        self.assertTrue((sub / "r-pr-1-abcdef0.html").exists())
        self.assertEqual(len(list(self.out.iterdir())), 6)

    def test_pr_url_github(self):
        a = self.review("repo-pr-5-abcdef0.html", 0)
        b = self.review("repo-pr-5-1234567.html", 0)
        c = self.review("repo-pr-50-abcdef0.html", 0)
        d = self.review("other-pr-5-abcdef0.html", 0)
        res = self.run_prune(pr_url="https://github.com/o/repo/pull/5")
        self.assertEqual(sorted(res["removed"]), sorted([str(a), str(b)]))
        self.assertTrue(c.exists() and d.exists())

    def test_pr_url_codecommit(self):
        a = self.review("my.repo-pr-12-abcdef0.html", 0)
        b = self.review("my.repo-pr-13-abcdef0.html", 0)
        url = "https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/my.repo/pull-requests/12/changes"
        res = self.run_prune(pr_url=url)
        self.assertEqual(res["removed"], [str(a)])
        self.assertTrue(b.exists())

    def test_out_override(self):
        other = self.root / "other"
        other.mkdir()
        p = self.write(other / "r-pr-1-abcdef0.html", TAG)
        res = self.run_prune(all=True, out=str(other))
        self.assertEqual(res["removed"], [str(p)])

    def test_missing_out_dir(self):
        res = self.run_prune(all=True, out=str(self.root / "nope"))
        self.assertEqual(res["removed"], [])
        self.assertEqual(res["kept"], 0)

    def test_vanished_file_skipped(self):
        a = self.review("r-pr-1-abcdef0.html", 0)
        real_unlink = os.unlink

        def flaky(path, *x, **k):
            real_unlink(path)
            raise FileNotFoundError(path)

        with mock.patch.object(prune.os, "unlink", flaky):
            res = self.run_prune(all=True)
        self.assertEqual(res["removed"], [])
        self.assertFalse(a.exists())

    def test_cli(self):
        a = self.review("r-pr-1-abcdef0.html", 30)
        res = self.run_cli("prune", "--auto", "--json", **self.env_patch)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.json()["removed"], [str(a)])
