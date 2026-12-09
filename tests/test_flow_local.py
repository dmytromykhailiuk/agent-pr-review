import json
import os
import re
import stat
import subprocess
import time
import unittest
from pathlib import Path

from _flow import (
    CC_REMOTE, CC_URL, GH_REMOTE, GH_URL, FlowTestCase, find_live_vloop, fixture, git_subcommand,
    vloop_hermetic_env,
)

from prreviewlib.util import DIFF_FLAGS, run_git

LIVE_VLOOP = find_live_vloop()
GENERATOR = '<meta name="generator" content="agent-pr-review">'
DAY = 86400


def numbered(stem, count, changed=()):
    return "".join(
        f"{stem} line {n} changed by the PR\n" if n in changed else f"{stem} line {n}\n" for n in range(1, count + 1)
    )


BASE_FILES = {
    "README.md": "payments\n",
    "src/publisher.ts": numbered("publisher", 45),
    "src/cache.ts": numbered("cache", 50),
    "src/legacy.ts": "export const legacy = true;\n",
}
PR_FILES = {
    "src/publisher.ts": numbered("publisher", 45, changed=(3, 40)),
    "src/cache.ts": numbered("cache", 50, changed=(10, 30, 44)),
    "src/api.ts": numbered("api", 20),
    "src/legacy.ts": None,
}
MAIN_FILES = {"README.md": "payments service\n"}
PR_PATHS = {"src/publisher.ts", "src/cache.ts", "src/api.ts", "src/legacy.ts"}

VAULT_VERDICT = {
    "schema": 2,
    "role": "vault",
    "verdict": "fail",
    "summary": "The retry change breaks the retry-policy convention.",
    "findings": [{
        "id": "V1",
        "severity": "blocker",
        "confidence": "high",
        "category": "convention",
        "title": "Retry counter is not reset",
        "problem": "The must rule says every retry counter resets after a successful send.",
        "file": "src/publisher.ts",
        "line": 3,
        "suggestion": "Reset the counter after a successful send.",
        "guardrail_ref": "payments/conventions/retry-policy",
    }],
    "suggestions": [],
}


def final_message(verdict):
    return ("I compared the diff with the vault guardrails and the covering notes.\n\n"
            "One must rule is violated.\n\n```json\n" + json.dumps(verdict, indent=2) + "\n```\n")


class LocalFlowCase(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.vault_dir = self.root / "vault-home" / "payments"
        self.vault_dir.mkdir(parents=True)

    def origin_and_clone(self, remote_url, pull_ref="refs/pull/7/head", publish=True):
        info = self.build_origin(BASE_FILES, PR_FILES, MAIN_FILES, pull_ref=pull_ref)
        clone = self.make_user_clone(info, remote_url)
        if publish:
            self.publish_pr(info)
        self.dirty_clone(clone, "src/publisher.ts")
        return info, clone

    def gh_view(self, info, head_sha=None):
        view = fixture("gh-pr-view.json")
        view.update(baseRefOid=info["base_sha"], headRefOid=head_sha or info["head_sha"],
                    headRefName=info["pr_branch"], url=GH_URL)
        return view

    def aws_pr(self, info):
        data = fixture("aws-get-pull-request.json")
        target = data["pullRequest"]["pullRequestTargets"][0]
        target.update(sourceCommit=info["head_sha"], destinationCommit=info["base_sha"],
                      mergeBase=info["merge_base"], sourceReference=f"refs/heads/{info['pr_branch']}",
                      destinationReference="refs/heads/main")
        return data

    def vault_resolve(self, clone):
        data = fixture("vault-resolve-initialized.json")
        data.update(vault_dir=str(self.vault_dir), repo_root=str(clone), main_root=str(clone),
                    code_root=str(clone))
        return data

    def judge_findings(self):
        return self.rewrite_findings(fixture("vloop-judge-standalone-fail.json"),
                                     {("src/publisher.ts", 20): ("src/publisher.ts", 5)})

    def seed_out_dir(self):
        self.out.mkdir()
        old = self.out / "payments-pr-3-abcdef1.html"
        old.write_text(f"<!doctype html>\n<html><head>{GENERATOR}</head></html>\n", encoding="utf-8")
        unrelated = self.out / "notes.html"
        unrelated.write_text("<html>mine</html>\n", encoding="utf-8")
        past = time.time() - 30 * DAY
        for path in (old, unrelated):
            os.utime(path, (past, past))
        return old, unrelated

    def fetch_calls(self):
        return [c["argv"] for c in self.git_calls() if git_subcommand(c["argv"]) == "fetch"]

    def worktree_paths(self, clone):
        out = self.git(clone, "worktree", "list", "--porcelain")
        return [os.path.realpath(line[len("worktree "):]) for line in out.splitlines() if line.startswith("worktree ")]

    def check_prepare(self, prep, pr, info, clone):
        workdir = Path(prep["workdir"])
        self.assertEqual(workdir.parent, self.tmp / "agent-pr-review")
        self.assertEqual(stat.S_IMODE(workdir.stat().st_mode), 0o700)
        self.assertEqual(prep["mode"], "local")
        for key in ("worktree", "patch", "brief_file"):
            self.assertTrue(Path(prep[key]).exists(), key)
        self.assertEqual(Path(prep["patch"]), workdir / "diff.patch")
        self.assertEqual(Path(prep["worktree"]), workdir / "wt")
        self.assertEqual(Path(prep["brief_file"]), workdir / "brief.md")

        stored = json.loads((workdir / "pr.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["merge_base"], info["merge_base"])
        self.assertEqual({k: stored[k] for k in ("url", "head_sha", "clone", "mode")},
                         {k: pr[k] for k in ("url", "head_sha", "clone", "mode")})

        expected_patch = run_git(clone, ["diff", *DIFF_FLAGS, info["merge_base"], info["head_sha"]])
        self.assertEqual((workdir / "diff.patch").read_text(encoding="utf-8"), expected_patch)
        self.assertNotIn("README.md", expected_patch)
        self.assertEqual(prep["files"], len(PR_PATHS))
        self.assertEqual(prep["vloop_target"], f"{info['merge_base']}..{info['head_sha']}")

        wt = workdir / "wt"
        self.assertEqual(self.git(wt, "rev-parse", "HEAD").strip(), info["head_sha"])
        self.assertEqual(self.git(wt, "symbolic-ref", "-q", "HEAD", check=False), "")
        porcelain = self.git(clone, "worktree", "list", "--porcelain")
        block = porcelain.split(f"worktree {os.path.realpath(wt)}\n", 1)
        self.assertEqual(len(block), 2, porcelain)
        self.assertIn("detached", block[1].split("\n\n", 1)[0])

        brief = (workdir / "brief.md").read_text(encoding="utf-8")
        self.assertIn(pr["title"], brief)
        self.assertIn(pr["url"], brief)
        self.assertIn(pr["description"].splitlines()[0], brief)

        guardrails = json.loads((workdir / "vault" / "guardrails.json").read_text(encoding="utf-8"))
        covering = json.loads((workdir / "vault" / "covering.json").read_text(encoding="utf-8"))
        self.assertEqual(guardrails, fixture("vault-guardrails.json"))
        self.assertEqual(covering, fixture("vault-covering.json"))
        vault_calls = {argv[0]: argv for argv in self.calls("vault") if argv[0] in ("guardrails", "covering")}
        self.assertEqual(vault_calls["guardrails"][:3], ["guardrails", "--cwd", str(wt)])
        self.assertEqual(set(vault_calls["guardrails"][vault_calls["guardrails"].index("--paths") + 1:]), PR_PATHS)
        self.assertEqual(vault_calls["covering"][:3], ["covering", "--cwd", str(wt)])
        self.assertEqual(set(vault_calls["covering"][vault_calls["covering"].index("--") + 1:]), PR_PATHS)
        return workdir

    def run_review_steps(self, workdir, vloop_run):
        task = self.step("task", "vault", "--workdir", workdir, "--json")
        self.assertEqual(task["role"], "vault")
        self.assertEqual(task["agent"], "agent-pr-review:pr-vault-check")
        task_file = Path(task["task_file"])
        self.assertEqual(task_file, workdir / "tasks" / "vault.md")
        text = task_file.read_text(encoding="utf-8")
        self.assertNotIn("{{", text)
        for path in (workdir / "diff.patch", workdir / "vault" / "guardrails.json",
                     workdir / "vault" / "covering.json", workdir / "wt", self.vault_dir):
            self.assertIn(str(path), text)

        recorded = self.step("record", "vault", "--workdir", workdir, stdin=final_message(VAULT_VERDICT))
        self.assertEqual(recorded, {"role": "vault", "verdict": "fail", "findings": 1})
        stored = json.loads((workdir / "verdicts" / "vault.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["role"], "vault")
        self.assertEqual(stored["findings"][0]["id"], "V1")

        args = ["render", "--workdir", workdir, "--json"]
        if vloop_run:
            args[3:3] = ["--vloop-run", vloop_run]
        return self.step(*args)

    def check_payload(self, rendered, info, judge):
        html = Path(rendered["html"])
        self.assertEqual(html.parent, self.out)
        self.assertTrue(html.name.endswith(f"-{info['head_sha'][:7]}.html"), html.name)
        payload = self.payload(html)
        files = {f["path"]: f for f in payload["files"]}
        self.assertEqual(set(files), PR_PATHS)
        self.assertEqual(files["src/api.ts"]["status"], "added")
        self.assertEqual(files["src/legacy.ts"]["status"], "deleted")
        self.assertEqual(files["src/publisher.ts"]["status"], "modified")
        self.assertEqual((files["src/publisher.ts"]["additions"], files["src/publisher.ts"]["deletions"]), (2, 2))

        self.assertEqual(payload["result"], "FAIL")
        self.assertEqual(rendered["result"], "FAIL")
        by_key = {(f["role"], f["id"]): f for f in payload["findings"]}
        expected = {(f["role"], f["id"]): f for f in judge["findings"]}
        expected[("vault", "V1")] = dict(VAULT_VERDICT["findings"][0], role="vault")
        self.assertEqual(set(by_key), set(expected))
        for key, want in expected.items():
            got = by_key[key]
            self.assertEqual((got["file"], got["line"]), (want["file"], want["line"]), key)
            self.assertIn(got["line"], self.new_lines(files[got["file"]]), key)
            self.assertEqual(got["suggestion"], want["suggestion"], key)
        self.assertTrue(by_key[("vault", "V1")]["blocking"])
        self.assertEqual(by_key[("reviewer", "R2")]["downgraded_from"], "major")
        roles = {r["role"]: r for r in payload["roles"]}
        self.assertEqual({k: r["verdict"] for k, r in roles.items()},
                         {"reviewer": "FAIL", "security": "FAIL", "perf": "PASS", "vault": "FAIL"})
        self.assertTrue(roles["perf"]["advisory"])
        self.assertEqual(roles["reviewer"]["counts"], {"blocking": 1, "minor": 3})
        self.assertEqual({(s["role"], s["file"], s["line"]) for s in payload["suggestions"]},
                         {("reviewer", "src/publisher.ts", 5), ("perf", "src/cache.ts", 5)})
        self.assertEqual(payload["pr"]["head_sha"], info["head_sha"])
        self.assertEqual(payload["pr"]["mode"], "local")
        return payload

    def check_prune(self, html, old, unrelated):
        listed = self.step("prune", "--all", "--dry-run", "--json")
        self.assertTrue(listed["dry_run"])
        self.assertIn(str(html), listed["removed"])
        self.assertNotIn(str(unrelated), listed["removed"])
        self.assertTrue(Path(html).is_file())
        pruned = self.step("prune", "--auto", "--keep", html, "--json")
        self.assertEqual(pruned["removed"], [str(old)])
        self.assertEqual(pruned["kept"], 1)
        self.assertFalse(pruned["dry_run"])
        self.assertFalse(old.exists())
        self.assertTrue(Path(html).is_file())
        self.assertTrue(unrelated.is_file())

    def check_cleanup(self, workdir, clone):
        wt = os.path.realpath(workdir / "wt")
        self.assertIn(wt, self.worktree_paths(clone))
        first = self.step("cleanup", "--workdir", workdir, "--json")
        self.assertEqual(first, {"removed_worktree": True, "removed_workdir": True})
        self.assertNotIn(wt, self.worktree_paths(clone))
        self.assertFalse(workdir.exists())
        second = self.step("cleanup", "--workdir", workdir, "--json")
        self.assertEqual(second, {"removed_worktree": False, "removed_workdir": False})


class TestLocalFlowGitHub(LocalFlowCase):
    def test_full_chain_leaves_the_user_checkout_untouched(self):
        info, clone = self.origin_and_clone(GH_REMOTE)
        judge = self.judge_findings()
        self.install_fakes(gh_view=self.gh_view(info), vault_resolve=self.vault_resolve(clone),
                           guardrails=fixture("vault-guardrails.json"), covering=fixture("vault-covering.json"),
                           findings=judge)
        old, unrelated = self.seed_out_dir()
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(GH_URL)
        self.assertEqual((pr["mode"], pr["reason"]), ("local", "ok"))
        self.assertEqual(pr["clone"], str(clone))
        self.assertEqual([c["path"] for c in pr["clones"]], [str(clone)])
        self.assertEqual(pr["clones"][0]["remote_url"], GH_REMOTE)
        self.assertEqual((pr["head_sha"], pr["base_sha"], pr["merge_base"]),
                         (info["head_sha"], info["base_sha"], None))
        self.assertEqual((pr["head_fetch_ref"], pr["base_fetch_ref"]), ("pull/7/head", "main"))
        self.assertEqual(pr["vault"], {"initialized": True, "vault_dir": str(self.vault_dir), "slug": "payments"})
        self.assertEqual(pr["tools"], {"vloop": str(self.bin / "vloop"), "vault": str(self.bin / "vault")})

        prep = self.prepare(pr_file, env=self.redirect_env(GH_REMOTE, info["origin"])).json()
        self.assertEqual(self.fetch_calls()[-1][-3:], ["origin", "pull/7/head", "main"])
        workdir = self.check_prepare(prep, pr, info, clone)

        rendered = self.run_review_steps(workdir, "R1")
        self.assertIn(["findings", "--run", "R1", "--json"], self.calls("vloop"))
        payload = self.check_payload(rendered, info, judge)
        self.assertEqual(Path(rendered["html"]).name, f"payments-pr-7-{info['head_sha'][:7]}.html")
        self.assertEqual(rendered["counts"]["findings"], len(payload["findings"]))

        self.check_prune(rendered["html"], old, unrelated)
        self.check_cleanup(workdir, clone)

        changed = self.assert_clone_untouched(before, self.snapshot(clone))
        self.assertIn("objects", changed)
        self.assertEqual(self.git_writes_in(clone), [])

    def test_prepare_fails_when_the_origin_has_no_pull_ref(self):
        info, clone = self.origin_and_clone(GH_REMOTE, pull_ref=None)
        self.install_fakes(gh_view=self.gh_view(info), vault_resolve=self.vault_resolve(clone),
                           findings=self.judge_findings())
        self.git(info["origin"], "update-ref", "-d", f"refs/heads/{info['pr_branch']}")
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(GH_URL)
        self.assertEqual(pr["mode"], "local")
        failed = self.prepare(pr_file, env=self.redirect_env(GH_REMOTE, info["origin"]), expect=2)
        self.assertEqual(failed.error()["error"], "fetch_failed")
        self.assert_failure_left_nothing(clone, before)

    def test_prepare_fails_when_the_head_sha_is_not_in_the_origin(self):
        info, clone = self.origin_and_clone(GH_REMOTE)
        self.git(info["seed"], "checkout", "-q", info["pr_branch"])
        unpublished = self.commit_files(info["seed"], {"src/api.ts": numbered("api", 21)}, "not pushed")
        self.install_fakes(gh_view=self.gh_view(info, head_sha=unpublished),
                           vault_resolve=self.vault_resolve(clone), findings=self.judge_findings())
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(GH_URL)
        self.assertEqual(pr["head_sha"], unpublished)
        failed = self.prepare(pr_file, env=self.redirect_env(GH_REMOTE, info["origin"]), expect=2)
        self.assertEqual(failed.error()["error"], "sha_missing")
        self.assertIn(unpublished, failed.error()["message"])
        self.assert_failure_left_nothing(clone, before)

    def assert_failure_left_nothing(self, clone, before):
        self.assertEqual(self.workdirs(), [])
        guessed = self.tmp / "agent-pr-review" / "payments-7-19700101-000000"
        cleaned = self.step("cleanup", "--workdir", guessed, "--json")
        self.assertEqual(cleaned, {"removed_worktree": False, "removed_workdir": False})
        self.assertEqual(self.worktree_paths(clone), [str(clone)])
        self.assert_clone_untouched(before, self.snapshot(clone))
        self.assertEqual(self.git_writes_in(clone), [])


class TestLocalFlowCodeCommit(LocalFlowCase):
    def test_full_chain_fetches_the_full_source_and_destination_references(self):
        info, clone = self.origin_and_clone(CC_REMOTE, pull_ref=None)
        judge = self.judge_findings()
        self.install_fakes(aws_pr=self.aws_pr(info), vault_resolve=self.vault_resolve(clone),
                           guardrails=fixture("vault-guardrails.json"), covering=fixture("vault-covering.json"),
                           findings=judge)
        old, unrelated = self.seed_out_dir()
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(CC_URL)
        self.assertEqual((pr["host"], pr["repo"], pr["id"], pr["region"]),
                         ("codecommit", "payments-service", 123, "eu-west-1"))
        self.assertEqual((pr["mode"], pr["reason"], pr["clone"]), ("local", "ok", str(clone)))
        self.assertEqual((pr["head_fetch_ref"], pr["base_fetch_ref"]),
                         (f"refs/heads/{info['pr_branch']}", "refs/heads/main"))
        self.assertEqual((pr["head_ref"], pr["base_ref"]), (info["pr_branch"], "main"))
        self.assertEqual(pr["merge_base"], info["merge_base"])
        self.assertEqual(pr["author"], "alice.smith")

        prep = self.prepare(pr_file, env=self.redirect_env(CC_REMOTE, info["origin"])).json()
        fetches = self.fetch_calls()
        self.assertEqual(len(fetches), 1, fetches)
        self.assertEqual(fetches[0][-3:], ["origin", f"refs/heads/{info['pr_branch']}", "refs/heads/main"])
        self.assertIn("--no-tags", fetches[0])
        workdir = self.check_prepare(prep, pr, info, clone)

        rendered = self.run_review_steps(workdir, "R1")
        self.assertEqual(Path(rendered["html"]).name, f"payments-service-pr-123-{info['head_sha'][:7]}.html")
        self.check_payload(rendered, info, judge)
        self.check_prune(rendered["html"], old, unrelated)
        self.check_cleanup(workdir, clone)

        changed = self.assert_clone_untouched(before, self.snapshot(clone))
        self.assertIn("objects", changed)
        self.assertEqual(self.git_writes_in(clone), [])


LIVE_VERDICT = {
    "schema": 2,
    "role": "reviewer",
    "verdict": "fail",
    "summary": "The retry counter is never reset.",
    "findings": [{
        "id": "R1",
        "severity": "blocker",
        "confidence": "high",
        "category": "correctness",
        "file": "src/publisher.ts",
        "line": 3,
        "title": "Retry counter never resets",
        "problem": "The counter changed on line 3 is only reset in the constructor.",
        "scenario": "Publish fails twice, then succeeds; the next failure gives up after one retry instead of three.",
        "suggestion": "Reset the counter after a successful send.",
    }],
    "suggestions": [],
}


@unittest.skipUnless(LIVE_VLOOP, "the real vloop CLI was not found")
class TestLocalFlowLiveVloop(LocalFlowCase):
    def vloop(self, env, *args):
        proc = subprocess.run([LIVE_VLOOP, *args], env=env, cwd=str(self.root), capture_output=True, text=True,
                              timeout=180)
        self.assertEqual(proc.returncode, 0, f"vloop {' '.join(args)}\n{proc.stdout}\n{proc.stderr}")
        return proc.stdout

    def test_real_vloop_standalone_run_in_the_detached_worktree(self):
        info, clone = self.origin_and_clone(GH_REMOTE)
        self.install_fakes(gh_view=self.gh_view(info), vault_resolve=self.vault_resolve(clone),
                           guardrails=fixture("vault-guardrails.json"), covering=fixture("vault-covering.json"),
                           vloop=False)
        env = vloop_hermetic_env(self.root, self.flow_env)
        env["VLOOP_CLI"] = LIVE_VLOOP
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(GH_URL, env=env)
        self.assertEqual(pr["tools"]["vloop"], LIVE_VLOOP)
        prep = self.prepare(pr_file, env=self.redirect_env(GH_REMOTE, info["origin"], env=env)).json()
        workdir = Path(prep["workdir"])

        out = self.vloop(env, "begin", "--standalone", "--roles", "reviewer", "--no-triage",
                         "--target", prep["vloop_target"], "--repo", prep["worktree"], "--ux", "off",
                         "--brief-file", prep["brief_file"])
        m = re.search(r"\brun (\S+)", out)
        self.assertIsNotNone(m, out)
        run_id = m.group(1)
        self.assertIn(info["head_sha"], out)

        verdict_file = self.root / "reviewer-verdict.json"
        verdict_file.write_text(json.dumps(LIVE_VERDICT), encoding="utf-8")
        self.vloop(env, "record", "reviewer", "--run", run_id, "--file", str(verdict_file))
        self.vloop(env, "judge", "--run", run_id)

        rendered = self.run_review_steps_live(workdir, run_id, env)
        payload = self.payload(rendered["html"])
        reviewer = [f for f in payload["findings"] if f["role"] == "reviewer"]
        self.assertEqual(len(reviewer), 1, payload["findings"])
        self.assertEqual((reviewer[0]["id"], reviewer[0]["file"], reviewer[0]["line"], reviewer[0]["title"]),
                         ("R1", "src/publisher.ts", 3, "Retry counter never resets"))
        roles = {r["role"]: r for r in payload["roles"]}
        self.assertIn("reviewer", roles)
        self.assertNotEqual(roles["reviewer"]["verdict"], "INCONCLUSIVE", roles["reviewer"])
        self.assertEqual(roles["vault"]["verdict"], "FAIL")
        self.assertEqual(payload["result"], "FAIL")

        cleaned = self.step("cleanup", "--workdir", workdir, "--json", env=env)
        self.assertEqual(cleaned, {"removed_worktree": True, "removed_workdir": True})
        self.assert_clone_untouched(before, self.snapshot(clone))

    def run_review_steps_live(self, workdir, run_id, env):
        self.step("record", "vault", "--workdir", workdir, stdin=final_message(VAULT_VERDICT), env=env)
        return self.step("render", "--workdir", workdir, "--vloop-run", run_id, "--json", env=env)


if __name__ == "__main__":
    unittest.main()
