import copy
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from _base import REPO

from prreviewlib import render

NODE = shutil.which("node")
ASSETS = REPO / "skills" / "review-pr" / "assets"
FIXTURE = ASSETS / "fixture.json"
VIEWER_JS = (ASSETS / "viewer.js").read_text(encoding="utf-8")
VIEWER_HTML = (ASSETS / "viewer.html").read_text(encoding="utf-8")
DATA_SCRIPT_RE = re.compile(r'<script id="apr-data">(.*?)</script>', re.S)
SCRIPT_RE = re.compile(r"<script[^>]*>(.*?)</script>", re.S)

READ_KEYS = {
    "pr": ("host", "repo", "id", "head_sha", "title"),
    "files": ("id", "path", "old_path", "status", "additions", "deletions", "language", "too_large", "omitted", "hunks"),
    "hunks": ("header", "old_start", "old_lines", "new_start", "new_lines", "lines"),
    "lines": ("type", "old", "new", "text"),
    "findings": ("role", "id", "severity", "blocking", "downgraded_from", "title", "problem", "suggestion", "file", "line"),
    "suggestions": ("role", "id", "text", "file", "line"),
    "roles": ("role", "verdict", "summary", "advisory", "counts"),
}
LINE_TYPES = {"context", "add", "del", "meta"}
VIEWER_STATUSES = {"added", "deleted", "modified", "renamed", "binary"}
HOSTILE_TITLE = "</script><!--     </SCRIPT >"


def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def hostile():
    data = fixture()
    data["pr"]["title"] = HOSTILE_TITLE
    data["findings"][0]["title"] = HOSTILE_TITLE
    for f in data["files"]:
        for hk in f["hunks"]:
            if hk["lines"]:
                hk["lines"][0]["text"] = "</SCRIPT><!-- "
                return data
    raise AssertionError("fixture has no diff lines")


PAYLOADS = {"fixture": fixture, "hostile": hostile}


def data_script(html):
    scripts = DATA_SCRIPT_RE.findall(html)
    assert len(scripts) == 1, len(scripts)
    return scripts[0]


def objects(payload):
    files = payload["files"]
    hunks = [hk for f in files for hk in f["hunks"]]
    lines = [ln for hk in hunks for ln in hk["lines"]]
    return {
        "pr": [payload["pr"]],
        "files": files,
        "hunks": hunks,
        "lines": lines,
        "findings": payload["findings"],
        "suggestions": payload["suggestions"],
        "roles": payload["roles"],
    }


def rendered():
    for name, make in PAYLOADS.items():
        payload = make()
        yield name, payload, render.build_html(copy.deepcopy(payload))


class PayloadViewerTest(unittest.TestCase):
    def test_exactly_one_data_script_and_no_network(self):
        for name, _payload, html in rendered():
            with self.subTest(payload=name):
                self.assertEqual(len(DATA_SCRIPT_RE.findall(html)), 1)
                self.assertEqual(len(SCRIPT_RE.findall(html)), 3)
                self.assertNotRegex(html, r"(?i)<script[^>]*\ssrc\s*=")
                self.assertNotRegex(html, r"(?i)<link[^>]*\shref\s*=")
                code = DATA_SCRIPT_RE.sub("", html)
                for needle in ("fetch(", "XMLHttpRequest", "/api/"):
                    self.assertNotIn(needle, code)

    def test_viewer_is_read_only_and_makes_no_network_requests(self):
        for name, text in (("viewer.js", VIEWER_JS), ("viewer.html", VIEWER_HTML)):
            for pattern in (r"(?i)textarea", r"(?i)contenteditable", r"(?i)<form\b", r"(?i)\bsubmit\b",
                            r"WebSocket", r"EventSource", r"sendBeacon", r"\bimport\s*\(", r"\.src\s*=",
                            r"\bfetch\s*\(", r"XMLHttpRequest"):
                with self.subTest(file=name, pattern=pattern):
                    self.assertIsNone(re.search(pattern, text))
            with self.subTest(file=name, check="urls"):
                urls = re.findall(r"https?://[^\s'\"<>)]*", text)
                self.assertLessEqual(set(urls), {"http://www.w3.org/2000/svg"})
        inputs = re.findall(r"h\(\s*'input'\s*,\s*\{[^}]*\}", VIEWER_JS)
        self.assertTrue(inputs)
        for call in inputs:
            self.assertIn("type: 'checkbox'", call)
        self.assertNotRegex(VIEWER_JS, r"(?i)<input\b(?![^>]*type=[\"']?checkbox)")
        acts = set(re.findall(r"act:\s*'([^']+)'", VIEWER_JS))
        self.assertTrue(acts)
        for act in acts:
            with self.subTest(act=act):
                self.assertNotRegex(act, r"(?i)expand|comment|score|submit|verdict|draft")

    def test_hostile_strings_cannot_break_out_of_the_script(self):
        html = render.build_html(hostile())
        self.assertNotRegex(data_script(html), r"(?i)</script|<!--")
        self.assertNotIn(" ", html)
        self.assertNotIn(" ", html)
        self.assertEqual(len(re.findall(r"(?i)</script", html)), 3)

    def test_viewer_reads_every_listed_key(self):
        for group, keys in READ_KEYS.items():
            for key in keys:
                with self.subTest(group=group, key=key):
                    self.assertRegex(VIEWER_JS, r"\.%s\b" % key)

    def test_every_key_the_viewer_reads_is_in_the_rendered_payload(self):
        for name, payload, _html in rendered():
            groups = objects(payload)
            for group, keys in READ_KEYS.items():
                self.assertTrue(groups[group], f"{name}: no {group} in payload")
                for key in keys:
                    with self.subTest(payload=name, group=group, key=key):
                        self.assertTrue(any(key in obj for obj in groups[group]))

    def test_counts_keys(self):
        for role in fixture()["roles"]:
            self.assertEqual(set(role["counts"]), {"blocking", "minor"})

    def test_line_types_are_known(self):
        for name, payload, _html in rendered():
            with self.subTest(payload=name):
                self.assertLessEqual({ln["type"] for ln in objects(payload)["lines"]}, LINE_TYPES)

    def test_file_statuses_are_ones_the_viewer_branches_on(self):
        for name, payload, _html in rendered():
            with self.subTest(payload=name):
                self.assertLessEqual({f["status"] for f in payload["files"]}, VIEWER_STATUSES)
        for status in ("added", "deleted", "renamed", "binary"):
            with self.subTest(status=status):
                self.assertRegex(VIEWER_JS, r"['\"]%s['\"]|\b%s\s*:" % (status, status))

    def test_findings_reference_known_roles_and_severities(self):
        payload = fixture()
        roles = {r["role"] for r in payload["roles"]}
        for f in payload["findings"] + payload["suggestions"]:
            self.assertIn(f["role"], roles)
        for f in payload["findings"]:
            self.assertIn(f["severity"], {"blocker", "major", "minor"})


@unittest.skipUnless(NODE, "node is not installed")
class NodeViewerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_node(self, args):
        return subprocess.run([NODE, *args], capture_output=True, text=True, timeout=60)

    def test_every_inline_script_parses(self):
        for name, _payload, html in rendered():
            for i, body in enumerate(SCRIPT_RE.findall(html)):
                with self.subTest(payload=name, script=i):
                    path = self.root / f"{name}{i}.js"
                    path.write_text(body, encoding="utf-8")
                    proc = self.run_node(["--check", str(path)])
                    self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_data_script_evaluates_to_the_payload(self):
        for name, payload, html in rendered():
            script = (
                "const window = {}; const document = {};\n"
                + data_script(html)
                + "\nprocess.stdout.write(JSON.stringify(DATA));\n"
            )
            path = self.root / f"data_{name}.js"
            path.write_text(script, encoding="utf-8")
            with self.subTest(payload=name):
                proc = self.run_node([str(path)])
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), payload)


if __name__ == "__main__":
    unittest.main()
