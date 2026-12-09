import io
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _base import IsolatedTestCase

from prreviewlib import tasks
from prreviewlib.errors import PrReviewError

PATCH = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,2 +1,3 @@
 import os
+import sys
 print(os.name)
diff --git a/docs/new file.md b/docs/new file.md
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/docs/new file.md
@@ -0,0 +1 @@
+hello
diff --git a/old.txt b/old.txt
deleted file mode 100644
index 4444444..0000000
--- a/old.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
diff --git a/lib/a.js b/lib/b.js
similarity index 100%
rename from lib/a.js
rename to lib/b.js
diff --git a/img/logo.png b/img/logo.png
new file mode 100644
index 0000000..5555555
Binary files /dev/null and b/img/logo.png differ
diff --git a/run.sh b/run.sh
old mode 100644
new mode 100755
"""
CHANGED = ["src/app.py", "docs/new file.md", "old.txt", "lib/b.js", "img/logo.png", "run.sh"]

VERDICT = {
    "schema": 2, "role": "vault", "verdict": "fail", "summary": "Breaks a MUST convention.",
    "findings": [{
        "id": "V1", "severity": "blocker", "confidence": "high", "category": "convention",
        "title": "Uses print", "problem": "Rule: \"MUST log via logger\"; diff: `print(os.name)`.",
        "file": "src/app.py", "line": 3, "fix": "Use the logger.", "guardrail_ref": "[[conventions/logging]]",
    }],
    "suggestions": [],
}


class WorkdirCase(IsolatedTestCase):
    def make_workdir(self, mode="local", reason="ok", description="Adds sys.\n\nSee {{not_a_placeholder}}."):
        workdir = self.tmp / "agent-pr-review" / "repo-7-20261209-120000"
        pr = {
            "contract": 1, "url": "https://github.com/acme/repo/pull/7", "host": "github",
            "owner": "acme", "repo": "repo", "id": 7, "region": None, "aws_profile": None,
            "title": "Add sys import", "description": description, "author": "octocat",
            "base_ref": "main", "head_ref": "feature/x", "base_fetch_ref": "main", "head_fetch_ref": "pull/7/head",
            "base_sha": "a" * 40, "head_sha": "b" * 40, "merge_base": "c" * 40,
            "clones": [], "clone": None,
            "vault": {"initialized": mode == "local", "vault_dir": str(self.home / "claude-vault" / "repo")
                      if mode == "local" else None, "slug": "repo" if mode == "local" else None},
            "mode": mode, "reason": reason, "tools": {"vloop": "/x/vloop", "vault": None},
        }
        self.write(workdir / "pr.json", json.dumps(pr))
        self.write(workdir / "diff.patch", PATCH)
        if mode == "local":
            self.write(workdir / "vault" / "guardrails.json", "{}")
            self.write(workdir / "vault" / "covering.json", "[]")
            (workdir / "wt").mkdir()
        else:
            self.write(workdir / "head" / "src" / "app.py", "import os\nimport sys\nprint(os.name)\n")
        return workdir


class ChangedPathsTest(IsolatedTestCase):
    def test_every_kind_of_file_section(self):
        self.assertEqual(tasks.changed_paths(PATCH), CHANGED)

    def test_quoted_path(self):
        patch = 'diff --git "a/q\\"x.txt" "b/q\\"x.txt"\n--- "a/q\\"x.txt"\n+++ "b/q\\"x.txt"\n@@ -1 +1 @@\n-a\n+b\n'
        self.assertEqual(tasks.changed_paths(patch), ['q"x.txt'])

    def test_empty_patch(self):
        self.assertEqual(tasks.changed_paths(""), [])


class RenderTemplateTest(IsolatedTestCase):
    def test_values_are_not_rescanned(self):
        self.assertEqual(tasks.render_template("A {{x}} B", {"x": "{{y}}"}), "A {{y}} B")

    def test_unknown_placeholder_fails(self):
        with self.assertRaises(KeyError):
            tasks.render_template("{{missing}}", {})


class TaskCliTest(WorkdirCase):
    def assert_complete(self, text, workdir):
        self.assertIsNone(re.search(r"\{\{[a-z_]+\}\}", text), "unreplaced placeholder")
        self.assertIn("write no file", text.lower())
        self.assertIn(str(workdir / "diff.patch"), text)
        self.assertIn("https://github.com/acme/repo/pull/7", text)
        self.assertIn("Add sys import", text)
        for path in CHANGED:
            self.assertIn(f"`{path}`", text)

    def test_task_vault_local(self):
        workdir = self.make_workdir(description="Adds sys.")
        res = self.run_cli("task", "vault", "--workdir", workdir, "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.json()
        self.assertEqual(out["role"], "vault")
        self.assertEqual(out["agent"], "agent-pr-review:pr-vault-check")
        task_file = Path(out["task_file"])
        self.assertTrue(task_file.is_absolute())
        self.assertEqual(task_file, workdir / "tasks" / "vault.md")
        text = task_file.read_text(encoding="utf-8")
        self.assert_complete(text, workdir)
        for p in (workdir / "vault" / "guardrails.json", workdir / "vault" / "covering.json", workdir / "wt",
                  self.home / "claude-vault" / "repo"):
            self.assertIn(str(p), text)
        self.assertNotIn("cwd", out)

    def test_task_visual_reviewer(self):
        workdir = self.make_workdir(mode="visual", reason="no_clone", description="Adds sys.")
        res = self.run_cli("task", "visual-reviewer", "--workdir", workdir, "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.json()
        self.assertEqual(out["role"], "visual-reviewer")
        self.assertEqual(out["agent"], "agent-verify-loop:verify-reviewer")
        text = Path(out["task_file"]).read_text(encoding="utf-8")
        self.assert_complete(text, workdir)
        self.assertIn(str(workdir / "head"), text)
        self.assertIn("no git", text.lower())
        self.assertIn("git show", text)
        self.assertIn('"role": "reviewer"', text)
        self.assertIn(f"head copy: `{workdir / 'head' / 'src' / 'app.py'}`", text)
        self.assertIn("`old.txt` (no head copy", text)

    def test_description_braces_kept_verbatim(self):
        workdir = self.make_workdir(mode="visual", reason="no_clone")
        res = self.run_cli("task", "visual-reviewer", "--workdir", workdir)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("See {{not_a_placeholder}}.", Path(res.json()["task_file"]).read_text(encoding="utf-8"))

    def test_task_vault_refused_in_visual_mode(self):
        workdir = self.make_workdir(mode="visual", reason="no_vault")
        res = self.run_cli("task", "vault", "--workdir", workdir, "--json")
        self.assertEqual(res.returncode, 2)
        err = res.error()
        self.assertEqual(err["error"], "workdir_missing")
        self.assertIn("local mode", err["message"])
        self.assertFalse((workdir / "tasks" / "vault.md").exists())

    def test_missing_workdir_and_inputs(self):
        res = self.run_cli("task", "visual-reviewer", "--workdir", self.root / "nope")
        self.assertEqual((res.returncode, res.error()["error"]), (2, "workdir_missing"))
        workdir = self.make_workdir()
        (workdir / "vault" / "covering.json").unlink()
        res = self.run_cli("task", "vault", "--workdir", workdir)
        self.assertEqual(res.error()["error"], "workdir_missing")
        self.assertIn("covering.json", res.error()["message"])
        (workdir / "pr.json").unlink()
        res = self.run_cli("task", "vault", "--workdir", workdir)
        self.assertEqual(res.error()["error"], "workdir_missing")

    def test_task_in_process_uses_package_templates(self):
        workdir = self.make_workdir()
        out = tasks.cmd_task(SimpleNamespace(role="vault", workdir=str(workdir)))
        self.assertTrue(Path(out["task_file"]).is_file())


class RecordCliTest(WorkdirCase):
    def test_record_vault_from_final_message_on_stdin(self):
        workdir = self.make_workdir()
        message = "Checked 6 files.\nOne MUST rule broken.\n\n```json\n" + json.dumps(VERDICT, indent=2) + "\n```\n"
        res = self.run_cli("record", "vault", "--workdir", workdir, stdin=message)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.json(), {"role": "vault", "verdict": "fail", "findings": 1})
        stored = json.loads((workdir / "verdicts" / "vault.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["findings"][0]["suggestion"], "Use the logger.")
        self.assertEqual(stored["findings"][0]["guardrail_ref"], "[[conventions/logging]]")
        self.assertNotIn("fix", stored["findings"][0])

    def test_record_reviewer_raw_json_from_file(self):
        workdir = self.make_workdir(mode="visual", reason="no_clone")
        verdict = dict(VERDICT, role="reviewer", verdict="pass", findings=[], run_id=None, mode="full")
        src = self.write(self.root / "final.json", json.dumps(verdict))
        res = self.run_cli("record", "reviewer", "--workdir", workdir, "--file", src)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.json(), {"role": "reviewer", "verdict": "pass", "findings": 0})
        stored = json.loads((workdir / "verdicts" / "reviewer.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["mode"], "full")

    def test_record_rejects_malformed_input(self):
        workdir = self.make_workdir()
        broken = dict(VERDICT)
        del broken["summary"]
        cases = [
            ("no json here", "no ```json block"),
            ("```json\n" + json.dumps(broken) + "\n```", "'summary'"),
            (json.dumps(dict(VERDICT, role="reviewer")), "recorded as 'vault'"),
        ]
        for text, needle in cases:
            res = self.run_cli("record", "vault", "--workdir", workdir, stdin=text)
            self.assertEqual(res.returncode, 2, text)
            err = res.error()
            self.assertEqual(err["error"], "bad_verdict")
            self.assertIn(needle, err["message"])
        self.assertFalse((workdir / "verdicts" / "vault.json").exists())

    def test_record_unreadable_file(self):
        workdir = self.make_workdir()
        res = self.run_cli("record", "vault", "--workdir", workdir, "--file", self.root / "missing.json")
        self.assertEqual((res.returncode, res.error()["error"]), (2, "bad_verdict"))

    def test_record_missing_workdir(self):
        res = self.run_cli("record", "vault", "--workdir", self.root / "nope", stdin=json.dumps(VERDICT))
        self.assertEqual((res.returncode, res.error()["error"]), (2, "workdir_missing"))

    def test_record_in_process_reads_stdin(self):
        workdir = self.make_workdir()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(VERDICT))):
            out = tasks.cmd_record(SimpleNamespace(role="vault", workdir=str(workdir), file=None))
        self.assertEqual(out["findings"], 1)


if __name__ == "__main__":
    unittest.main()
