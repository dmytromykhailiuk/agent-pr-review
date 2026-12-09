import argparse
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from _base import REPO, IsolatedTestCase

from prreviewlib import render
from prreviewlib.errors import PrReviewError

HEAD_SHA = "abcdef0123456789abcdef0123456789abcdef01"
NODE = shutil.which("node")
FIXTURE = REPO / "skills" / "review-pr" / "assets" / "fixture.json"
PAYLOAD_KEYS = {"pr", "generated_at", "result", "roles", "findings", "suggestions", "files"}
FINDING_KEYS = {"role", "id", "severity", "blocking", "downgraded_from", "title", "problem", "suggestion", "file", "line"}

PATCH = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,3 +1,4 @@
 import os
-x = 1
+x = 2
+y = 3
 print(x)
diff --git a/docs/notes.md b/docs/notes.md
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/docs/notes.md
@@ -0,0 +1,2 @@
+# Notes
+text
\\ No newline at end of file
"""

VLOOP_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-verify-loop", "version": "0.5.3", "contract": 1}))
    sys.exit(0)
if ARGV[:1] == ["findings"]:
    sys.stdout.write(canned("findings", ""))
    sys.stderr.write(canned("findings_err", ""))
    sys.exit(int(canned("findings_exit", "0")))
sys.exit(1)
"""


def vloop_finding(**kw):
    f = {"role": "reviewer", "id": "R1", "severity": "major", "blocking": True, "late": False, "stuck": False,
         "waived": False, "downgraded_from": None, "downgrade_reason": None, "category": "correctness",
         "confidence": "high", "file": "src/app.py", "line": 2, "title": "x changed", "problem": "x is 2 now",
         "scenario": "run it", "suggestion": "keep x at 1", "status": "new"}
    f.update(kw)
    return f


def vloop_role(state, blocking=0, minor=0, advisory=False):
    info = {"state": state, "carried": False, "carried_from": None, "verdict_path": "attempt-1/x.json",
            "blocking": blocking, "minor": minor, "suggestions": 0, "downgraded": 0, "reasons": [], "notes": [],
            "blocking_by_severity": {"blocker": 0, "major": blocking}}
    if advisory:
        info["advisory"] = True
    return info


def judge(result, roles, findings=(), suggestions=()):
    return {"schema": 1, "run_id": "R-1", "attempt": 1, "kind": "standalone", "result": result, "escalate": None,
            "roles": roles, "findings": list(findings), "suggestions": list(suggestions), "unverified": [],
            "warnings": [], "roles_order": list(roles), "status_line": ""}


def plugin_verdict(role, verdict, findings=(), suggestions=()):
    return {"schema": 2, "role": role, "verdict": verdict, "summary": f"{role} summary",
            "findings": list(findings), "suggestions": list(suggestions)}


def pfinding(fid, severity, **kw):
    f = {"id": fid, "severity": severity, "confidence": "high", "category": "convention", "title": f"{fid} title",
         "problem": f"{fid} problem", "file": "src/app.py", "line": 3}
    f.update(kw)
    return f


class RenderTestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "out"
        os.environ["AGENT_PR_REVIEW_OUT"] = str(self.out)

    def pr(self, **kw):
        pr = {"contract": 1, "url": "https://github.com/o/demo/pull/7", "host": "github", "owner": "o",
              "repo": "demo", "id": 7, "region": None, "aws_profile": None, "title": "Demo PR",
              "description": "d", "author": "dev", "base_ref": "main", "head_ref": "feature/x",
              "base_fetch_ref": "main", "head_fetch_ref": "pull/7/head", "base_sha": "1" * 40,
              "head_sha": HEAD_SHA, "merge_base": "1" * 40, "clones": [], "clone": None,
              "vault": {"initialized": False, "vault_dir": None, "slug": None}, "mode": "visual",
              "reason": "no_clone", "tools": {"vloop": None, "vault": None}}
        pr.update(kw)
        return pr

    def workdir(self, pr=None, patch=PATCH, verdicts=None):
        wd = self.root / "wd"
        wd.mkdir(exist_ok=True)
        self.write(wd / "pr.json", json.dumps(pr or self.pr()))
        if patch is not None:
            self.write(wd / "diff.patch", patch)
        for role, v in (verdicts or {}).items():
            self.write(wd / "verdicts" / f"{role}.json", json.dumps(v))
        return wd

    def render(self, wd, vloop_run=None, out=None):
        return render.cmd_render(argparse.Namespace(workdir=str(wd), vloop_run=vloop_run, out=out, json=True))

    def payload(self, html_path):
        html = Path(html_path).read_text(encoding="utf-8")
        m = re.search(r'<script id="apr-data">const DATA = (.*?);</script>', html, re.S)
        self.assertIsNotNone(m)
        return json.loads(m.group(1))

    def fake_vloop(self, data=None, exit_code=0, stderr=""):
        self.make_tool("vloop", VLOOP_SCRIPT)
        if data is not None:
            self.set_canned("vloop", "findings", json.dumps(data))
        self.set_canned("vloop", "findings_exit", str(exit_code))
        self.set_canned("vloop", "findings_err", stderr)


class OutputTest(RenderTestCase):
    def test_writes_one_self_contained_file(self):
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "pass")}))
        path = Path(res["html"])
        self.assertTrue(path.is_absolute())
        self.assertEqual(path, self.out / f"demo-pr-7-{HEAD_SHA[:7]}.html")
        self.assertEqual([p.name for p in self.out.iterdir()], [path.name])
        html = path.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"<script[^>]*\bsrc\s*=", html, re.I))
        self.assertIsNone(re.search(r"<link[^>]*\bhref\s*=", html, re.I))
        self.assertNotIn("<link", html.lower())
        self.assertNotIn("fetch(", html)
        self.assertNotIn("XMLHttpRequest", html)
        self.assertNotIn("/*__", html)
        self.assertIn("hljs", html)
        self.assertEqual(res["result"], "PASS")

    def test_generator_meta_in_first_4kb(self):
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "pass")}))
        head = Path(res["html"]).read_bytes()[:4096]
        self.assertIn(b'<meta name="generator" content="agent-pr-review">', head)

    def test_out_override_and_name_sanitized(self):
        other = self.root / "elsewhere"
        res = self.render(self.workdir(pr=self.pr(repo="we ird/repo", id="12")), out=str(other))
        self.assertEqual(Path(res["html"]), other / f"we-ird-repo-pr-12-{HEAD_SHA[:7]}.html")
        self.assertRegex(Path(res["html"]).name, r"^[A-Za-z0-9._-]+-pr-[0-9]+-[0-9a-f]{7}\.html$")
        self.assertFalse(self.out.exists())

    def test_default_out_dir_is_home_pr_reviews(self):
        os.environ.pop("AGENT_PR_REVIEW_OUT")
        res = self.render(self.workdir())
        self.assertEqual(Path(res["html"]).parent, self.home / "pr-reviews")

    def test_rerender_replaces_same_file(self):
        wd = self.workdir()
        first = self.render(wd)["html"]
        second = self.render(wd)["html"]
        self.assertEqual(first, second)
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_missing_workdir(self):
        with self.assertRaises(PrReviewError) as cm:
            self.render(self.root / "nope")
        self.assertEqual(cm.exception.code, "workdir_missing")

    def test_cli_render(self):
        wd = self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "fail", [pfinding("R1", "blocker")])})
        res = self.run_cli("render", "--workdir", wd, "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.json()
        self.assertEqual(set(out), {"html", "result", "counts"})
        self.assertEqual(out["result"], "FAIL")
        self.assertTrue(Path(out["html"]).is_file())
        missing = self.run_cli("render", "--workdir", self.root / "missing", "--json")
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(missing.error()["error"], "workdir_missing")


class EscapingTest(RenderTestCase):
    HOSTILE = "</script><!-- <script>alert(1)</script> \u2028 \u2029 & </SCRIPT >"

    def test_hostile_strings_stay_inside_the_data_script(self):
        patch = PATCH.replace("+y = 3", "+y = '</SCRIPT><!--' + '\u2028'")
        wd = self.workdir(pr=self.pr(title=self.HOSTILE),
                          patch=patch,
                          verdicts={"reviewer": plugin_verdict("reviewer", "pass", [pfinding("R1", "minor", title=self.HOSTILE)])})
        res = self.render(wd)
        html = Path(res["html"]).read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"</script", html, re.I)), 3)
        self.assertEqual(len(re.findall(r"<script", html, re.I)), 3)
        self.assertNotIn("\u2028", html)
        self.assertNotIn("\u2029", html)
        self.assertNotIn("<!--", html)
        data = self.payload(res["html"])
        self.assertEqual(data["pr"]["title"], self.HOSTILE)
        self.assertEqual(data["findings"][0]["title"], self.HOSTILE)
        texts = [ln["text"] for f in data["files"] for hk in f["hunks"] for ln in hk["lines"]]
        self.assertIn("y = '</SCRIPT><!--' + '\u2028'", texts)

    def test_script_safe_escapes_only_breakout_sequences(self):
        self.assertEqual(render.script_safe("a</script>b<!--c<SCRIPT d"), "a\\x3C/script>b\\x3C!--c\\x3CSCRIPT d")
        self.assertEqual(render.script_safe("if (a < b) x = '</div>';"), "if (a < b) x = '</div>';")

    def test_payload_json_round_trips(self):
        payload = {"a": "</script>\u2028&<>", "b": [1, None, True], "c": "ü 漢字"}
        self.assertEqual(json.loads(render.json_for_script(payload)), payload)
        self.assertNotRegex(render.json_for_script(payload), r"[<>&\u2028\u2029]")


class PayloadTest(RenderTestCase):
    def test_payload_shape(self):
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "pass", [pfinding("R1", "minor")])}))
        data = self.payload(res["html"])
        self.assertEqual(set(data), PAYLOAD_KEYS)
        self.assertEqual(set(data["pr"]), {"url", "host", "repo", "id", "title", "author", "base_ref", "head_ref",
                                           "head_sha", "mode", "reason"})
        self.assertEqual(set(data["roles"][0]), {"role", "verdict", "summary", "advisory", "counts"})
        self.assertEqual(set(data["roles"][0]["counts"]), {"blocking", "minor"})
        self.assertEqual(set(data["findings"][0]), FINDING_KEYS)
        self.assertRegex(data["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        f = {x["path"]: x for x in data["files"]}
        self.assertEqual(f["docs/notes.md"]["hunks"][0]["lines"][-1]["type"], "meta")

    def test_findings_land_at_file_and_line(self):
        findings = [pfinding("R1", "blocker", file="./src/app.py", line="3"),
                    pfinding("R2", "minor", file="docs/notes.md", line=None),
                    pfinding("R3", "major", file=None, line=None, fix="use fix alias")]
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "fail", findings)}))
        data = self.payload(res["html"])
        got = {f["id"]: f for f in data["findings"]}
        self.assertEqual((got["R1"]["file"], got["R1"]["line"]), ("src/app.py", 3))
        self.assertTrue(got["R1"]["blocking"])
        app = next(f for f in data["files"] if f["path"] == "src/app.py")
        new_lines = {ln["new"]: ln for hk in app["hunks"] for ln in hk["lines"] if ln["type"] != "del"}
        self.assertEqual(new_lines[3]["text"], "y = 3")
        self.assertEqual((got["R2"]["file"], got["R2"]["line"]), ("docs/notes.md", None))
        self.assertEqual((got["R3"]["file"], got["R3"]["suggestion"]), (None, "use fix alias"))
        self.assertFalse(got["R3"]["blocking"])

    def test_vault_guardrail_ref_is_kept_in_problem(self):
        v = plugin_verdict("vault", "fail", [pfinding("V1", "blocker", guardrail_ref="[[conventions#Rule]]")])
        res = self.render(self.workdir(pr=self.pr(mode="local", reason="ok"), verdicts={"vault": v}))
        data = self.payload(res["html"])
        vf = next(f for f in data["findings"] if f["id"] == "V1")
        self.assertIn("[[conventions#Rule]]", vf["problem"])
        self.assertEqual(vf["role"], "vault")


class CapTest(RenderTestCase):
    def test_too_large_flag_and_payload_cap(self):
        big = "".join(f"+row {i}\n" for i in range(3001))
        patch = (
            "diff --git a/a.txt b/a.txt\nnew file mode 100644\n--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1,2 @@\n+a\n+b\n"
            "diff --git a/big.txt b/big.txt\nnew file mode 100644\n--- /dev/null\n+++ b/big.txt\n@@ -0,0 +1,3001 @@\n" + big +
            "diff --git a/c.txt b/c.txt\nnew file mode 100644\n--- /dev/null\n+++ b/c.txt\n@@ -0,0 +1 @@\n+c\n"
        )
        res = self.render(self.workdir(patch=patch))
        files = {f["path"]: f for f in self.payload(res["html"])["files"]}
        self.assertTrue(files["big.txt"]["too_large"])
        self.assertEqual(len(files["big.txt"]["hunks"][0]["lines"]), 3001)
        self.assertFalse(any(f["omitted"] for f in files.values()))

        with mock.patch.object(render, "PAYLOAD_CAP", 2000):
            res = self.render(self.workdir(patch=patch))
        files = {f["path"]: f for f in self.payload(res["html"])["files"]}
        self.assertFalse(files["a.txt"]["omitted"])
        self.assertTrue(files["a.txt"]["hunks"])
        for path in ("big.txt", "c.txt"):
            self.assertTrue(files[path]["omitted"], path)
            self.assertEqual(files[path]["hunks"], [], path)
        self.assertTrue(files["big.txt"]["too_large"])
        self.assertEqual(files["big.txt"]["additions"], 3001)

    def test_too_large_json_marks_header_only_files(self):
        patch = (
            "diff --git a/huge.bin b/huge.bin\nindex 1111111..2222222 100644\n"
            "diff --git a/new.txt b/old.txt\nsimilarity index 90%\nrename from old.txt\nrename to new.txt\n"
            + PATCH
        )
        wd = self.workdir(patch=patch)
        self.write(wd / "too_large.json", json.dumps(["huge.bin", "old.txt", 5]))
        files = {f["path"]: f for f in self.payload(self.render(wd)["html"])["files"]}
        self.assertTrue(files["huge.bin"]["too_large"])
        self.assertEqual(files["huge.bin"]["hunks"], [])
        self.assertTrue(files["new.txt"]["too_large"])
        self.assertFalse(files["src/app.py"]["too_large"])
        self.assertTrue(files["src/app.py"]["hunks"])

    def test_missing_or_invalid_too_large_json_changes_nothing(self):
        patch = "diff --git a/huge.bin b/huge.bin\nindex 1111111..2222222 100644\n" + PATCH
        wd = self.workdir(patch=patch)
        before = self.payload(self.render(wd)["html"])["files"]
        self.assertFalse(any(f["too_large"] for f in before))
        self.write(wd / "too_large.json", "not json")
        after = self.payload(self.render(wd)["html"])["files"]
        self.assertEqual(before, after)

    def test_apply_cap_keeps_empty_files_unmarked(self):
        files = [{"hunks": [{"lines": ["x" * 50]}], "omitted": False}, {"hunks": [], "omitted": False}]
        render.apply_cap(files, cap=10)
        self.assertTrue(files[0]["omitted"])
        self.assertFalse(files[1]["omitted"])


class ResultRuleTest(RenderTestCase):
    def test_visual_reviewer_blocker_fails(self):
        v = plugin_verdict("reviewer", "fail", [pfinding("R1", "blocker"), pfinding("R2", "major")])
        res = self.render(self.workdir(verdicts={"reviewer": v}))
        self.assertEqual(res["result"], "FAIL")
        self.assertEqual((res["counts"]["blocking"], res["counts"]["minor"]), (1, 1))
        role = self.payload(res["html"])["roles"][0]
        self.assertEqual((role["role"], role["verdict"], role["counts"]), ("reviewer", "FAIL", {"blocking": 1, "minor": 1}))

    def test_visual_reviewer_major_only_passes(self):
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "fail", [pfinding("R1", "major")])}))
        self.assertEqual(res["result"], "PASS")

    def test_visual_missing_reviewer_is_inconclusive(self):
        res = self.render(self.workdir())
        self.assertEqual(res["result"], "INCONCLUSIVE")
        role = self.payload(res["html"])["roles"][0]
        self.assertEqual((role["role"], role["verdict"]), ("reviewer", "INCONCLUSIVE"))

    def test_inconclusive_verdict(self):
        res = self.render(self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "inconclusive")}))
        self.assertEqual(res["result"], "INCONCLUSIVE")

    def test_unreadable_verdict_is_inconclusive(self):
        wd = self.workdir()
        self.write(wd / "verdicts" / "reviewer.json", "{not json")
        self.assertEqual(self.render(wd)["result"], "INCONCLUSIVE")

    def test_local_vault_blocker_fails_even_when_vloop_passes(self):
        self.fake_vloop(judge("pass", {"reviewer": vloop_role("pass")}))
        v = plugin_verdict("vault", "fail", [pfinding("V1", "blocker")])
        res = self.render(self.workdir(pr=self.pr(mode="local", reason="ok"), verdicts={"vault": v}), vloop_run="R-1")
        self.assertEqual(res["result"], "FAIL")

    def local_pr(self):
        return self.pr(mode="local", reason="ok")

    def test_vault_blocker_fails_when_vloop_findings_error(self):
        self.fake_vloop(exit_code=1, stderr="attempt 1 of run R-1 has not been judged yet")
        v = plugin_verdict("vault", "fail", [pfinding("V1", "blocker")])
        res = self.render(self.workdir(pr=self.local_pr(), verdicts={"vault": v}), vloop_run="R-1")
        self.assertEqual(res["result"], "FAIL")
        roles = {r["role"]: r for r in self.payload(res["html"])["roles"]}
        self.assertEqual(roles["reviewer"]["verdict"], "INCONCLUSIVE")
        self.assertEqual(roles["vault"]["verdict"], "FAIL")

    def test_vault_blocker_fails_when_vloop_is_inconclusive(self):
        self.fake_vloop(judge("inconclusive", {"reviewer": vloop_role("inconclusive")}))
        v = plugin_verdict("vault", "fail", [pfinding("V1", "blocker")])
        res = self.render(self.workdir(pr=self.local_pr(), verdicts={"vault": v}), vloop_run="R-1")
        self.assertEqual(res["result"], "FAIL")

    def test_vloop_fail_wins_when_vault_verdict_is_missing(self):
        self.fake_vloop(judge("fail", {"reviewer": vloop_role("fail", blocking=1)}, [vloop_finding()]))
        res = self.render(self.workdir(pr=self.local_pr()), vloop_run="R-1")
        self.assertEqual(res["result"], "FAIL")
        roles = {r["role"]: r for r in self.payload(res["html"])["roles"]}
        self.assertEqual(roles["vault"]["verdict"], "INCONCLUSIVE")

    def test_visual_reviewer_blocker_fails_with_an_unreadable_extra_verdict(self):
        wd = self.workdir(verdicts={"reviewer": plugin_verdict("reviewer", "fail", [pfinding("R1", "blocker")])})
        self.write(wd / "verdicts" / "vault.json", "{not json")
        self.assertEqual(self.render(wd)["result"], "FAIL")

    def test_local_missing_vault_verdict_is_inconclusive(self):
        self.fake_vloop(judge("pass", {"reviewer": vloop_role("pass")}))
        res = self.render(self.workdir(pr=self.pr(mode="local", reason="ok")), vloop_run="R-1")
        self.assertEqual(res["result"], "INCONCLUSIVE")
        roles = {r["role"]: r for r in self.payload(res["html"])["roles"]}
        self.assertEqual(roles["vault"]["verdict"], "INCONCLUSIVE")
        self.assertEqual(roles["reviewer"]["verdict"], "PASS")

    def test_local_without_vloop_run_is_inconclusive(self):
        res = self.render(self.workdir(pr=self.pr(mode="local", reason="ok"),
                                       verdicts={"vault": plugin_verdict("vault", "pass")}))
        self.assertEqual(res["result"], "INCONCLUSIVE")

    def test_local_all_pass(self):
        self.fake_vloop(judge("pass", {"reviewer": vloop_role("pass")}))
        res = self.render(self.workdir(pr=self.pr(mode="local", reason="ok"),
                                       verdicts={"vault": plugin_verdict("vault", "pass", [pfinding("V1", "minor")])}),
                          vloop_run="R-1")
        self.assertEqual(res["result"], "PASS")


class VloopTest(RenderTestCase):
    def local(self, **verdicts):
        verdicts = verdicts or {"vault": plugin_verdict("vault", "pass")}
        return self.workdir(pr=self.pr(mode="local", reason="ok"), verdicts=verdicts)

    def test_findings_mapping(self):
        findings = [
            vloop_finding(),
            vloop_finding(role="security", id="S1", severity="blocker", file="./src/app.py", line=3, suggestion="fix it"),
            vloop_finding(id="R2", severity="minor", blocking=False, downgraded_from="major", line=None, file="docs/notes.md"),
            vloop_finding(role="perf", id="P1", severity="minor", blocking=False, line=4),
            vloop_finding(id="R9", waived=True, blocking=False),
        ]
        roles = {"reviewer": vloop_role("fail", blocking=1, minor=1), "security": vloop_role("fail", blocking=1),
                 "perf": vloop_role("pass", minor=1, advisory=True)}
        suggestions = [{"role": "reviewer", "id": "S1", "text": "split it", "file": "src/app.py", "line": 2}]
        self.fake_vloop(judge("fail", roles, findings, suggestions))
        res = self.render(self.local(), vloop_run="R-1")
        self.assertEqual(res["result"], "FAIL")
        self.assertIn(["findings", "--run", "R-1", "--json"], self.calls("vloop"))
        data = self.payload(res["html"])
        got = {f["id"]: f for f in data["findings"]}
        self.assertNotIn("R9", got)
        self.assertEqual(got["R1"]["suggestion"], "keep x at 1")
        self.assertIn("run it", got["R1"]["problem"])
        self.assertEqual((got["S1"]["role"], got["S1"]["file"], got["S1"]["line"]), ("security", "src/app.py", 3))
        self.assertEqual((got["R2"]["severity"], got["R2"]["downgraded_from"], got["R2"]["blocking"]), ("minor", "major", False))
        self.assertIsNone(got["R1"]["downgraded_from"])
        self.assertEqual(data["suggestions"], [{"role": "reviewer", "id": "S1", "text": "split it", "file": "src/app.py", "line": 2}])
        roles_out = {r["role"]: r for r in data["roles"]}
        self.assertEqual([r["role"] for r in data["roles"]], ["reviewer", "security", "perf", "vault"])
        self.assertTrue(roles_out["perf"]["advisory"])
        self.assertEqual(roles_out["reviewer"]["counts"], {"blocking": 1, "minor": 1})
        self.assertEqual(roles_out["security"]["verdict"], "FAIL")

    def test_counts_come_from_roles_not_severity(self):
        findings = [vloop_finding(severity="blocker", blocking=True), vloop_finding(id="R2", severity="blocker", blocking=True)]
        self.fake_vloop(judge("fail", {"reviewer": vloop_role("fail", blocking=1, minor=5)}, findings))
        res = self.render(self.local(), vloop_run="R-1")
        role = next(r for r in self.payload(res["html"])["roles"] if r["role"] == "reviewer")
        self.assertEqual(role["counts"], {"blocking": 1, "minor": 5})

    def test_result_is_uppercased_from_vloop(self):
        self.fake_vloop(judge("inconclusive", {"reviewer": vloop_role("inconclusive")}))
        self.assertEqual(self.render(self.local(), vloop_run="R-1")["result"], "INCONCLUSIVE")

    def test_advisory_perf_never_fails(self):
        roles = {"reviewer": vloop_role("pass"), "perf": vloop_role("pass", minor=1, advisory=True)}
        findings = [vloop_finding(role="perf", id="P1", severity="major", blocking=False)]
        self.fake_vloop(judge("pass", roles, findings))
        self.assertEqual(self.render(self.local(), vloop_run="R-1")["result"], "PASS")

    def test_findings_error_makes_vloop_roles_inconclusive(self):
        self.fake_vloop(exit_code=1, stderr="attempt 1 of run R-1 has not been judged yet")
        res = self.render(self.local(), vloop_run="R-1")
        self.assertEqual(res["result"], "INCONCLUSIVE")
        role = next(r for r in self.payload(res["html"])["roles"] if r["role"] == "reviewer")
        self.assertEqual(role["verdict"], "INCONCLUSIVE")
        self.assertIn("has not been judged yet", role["summary"])

    def test_invalid_json_is_inconclusive(self):
        self.make_tool("vloop", VLOOP_SCRIPT)
        self.set_canned("vloop", "findings", "not json")
        self.assertEqual(self.render(self.local(), vloop_run="R-1")["result"], "INCONCLUSIVE")

    def test_missing_vloop_is_inconclusive(self):
        res = self.render(self.local(), vloop_run="R-1")
        self.assertEqual(res["result"], "INCONCLUSIVE")
        role = next(r for r in self.payload(res["html"])["roles"] if r["role"] == "reviewer")
        self.assertIn("vloop", role["summary"])

    def test_vloop_reviewer_wins_over_plugin_reviewer_verdict(self):
        self.fake_vloop(judge("pass", {"reviewer": vloop_role("pass")}))
        wd = self.local(vault=plugin_verdict("vault", "pass"),
                        reviewer=plugin_verdict("reviewer", "fail", [pfinding("R1", "blocker")]))
        res = self.render(wd, vloop_run="R-1")
        self.assertEqual(res["result"], "PASS")
        self.assertEqual([r["role"] for r in self.payload(res["html"])["roles"]], ["reviewer", "vault"])


class FixtureTest(RenderTestCase):
    def test_fixture_covers_the_viewer_cases(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(set(data), PAYLOAD_KEYS)
        statuses = {f["status"] for f in data["files"]}
        self.assertTrue({"added", "deleted", "modified", "renamed", "binary"} <= statuses)
        self.assertTrue(any(f["too_large"] and f["hunks"] for f in data["files"]))
        self.assertGreaterEqual(len({f["language"] for f in data["files"]}), 4)
        types = {ln["type"] for f in data["files"] for hk in f["hunks"] for ln in hk["lines"]}
        self.assertEqual(types, {"context", "add", "del", "meta"})
        self.assertTrue({"blocker", "major", "minor"} <= {f["severity"] for f in data["findings"]})
        self.assertTrue(any(f["downgraded_from"] for f in data["findings"]))
        advisory = {r["role"] for r in data["roles"] if r["advisory"]}
        self.assertTrue(any(f["role"] in advisory for f in data["findings"]))
        self.assertTrue(data["suggestions"])
        for f in data["findings"]:
            self.assertEqual(set(f), FINDING_KEYS)

    def test_fixture_renders(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        html = render.build_html(data)
        m = re.search(r'<script id="apr-data">const DATA = (.*?);</script>', html, re.S)
        self.assertEqual(json.loads(m.group(1)), data)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_inline_scripts_parse(self):
        html = render.build_html(json.loads(FIXTURE.read_text(encoding="utf-8")))
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        self.assertEqual(len(scripts), 3)
        for i, body in enumerate(scripts):
            path = self.root / f"s{i}.js"
            path.write_text(body, encoding="utf-8")
            proc = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
