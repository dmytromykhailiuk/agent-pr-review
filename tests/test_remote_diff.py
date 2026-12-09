import base64
import json
import os
from pathlib import Path
from unittest import mock

from _base import IsolatedTestCase

from prreviewlib import remote_diff, util
from prreviewlib.errors import PrReviewError

FAKE_AWS = """
if "get-differences" in ARGV:
    for flag in ("--next-token", "--max-results", "--starting-token", "--max-items", "--page-size", "--no-paginate"):
        if flag in ARGV:
            fail("unexpected pagination flag " + flag, 9)
    emit("differences")
    sys.exit(0)
if "get-blob" in ARGV:
    blob = ARGV[ARGV.index("--blob-id") + 1]
    data = canned("blob-" + blob)
    if data is None:
        fail("An error occurred (BlobIdDoesNotExistException) when calling the GetBlob operation", 255)
    sys.stdout.write(json.dumps({"content": data}))
    sys.exit(0)
fail("unexpected aws call", 3)
"""

FAKE_GH = """
if ARGV[:2] == ["pr", "diff"]:
    if canned("diff_fail"):
        fail(canned("diff_fail"), 1)
    emit("diff")
    sys.exit(0)
if ARGV[:1] == ["api"]:
    target = [a for a in ARGV[1:] if not a.startswith("-")][0]
    if "/pulls/" in target:
        emit("files")
        sys.exit(0)
    if "/compare/" in target:
        emit("compare")
        sys.exit(0)
    if "/contents/" in target:
        path = target.split("/contents/", 1)[1].split("?", 1)[0]
        data = canned("content-" + path.replace("/", "__"))
        if data is None:
            fail("HTTP 404: Not Found", 1)
        sys.stdout.write(data)
        sys.exit(0)
fail("unexpected gh call", 3)
"""

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_M = "c" * 40


def b64(data):
    return base64.b64encode(data if isinstance(data, bytes) else data.encode("utf-8")).decode("ascii")


class SafePathTest(IsolatedTestCase):
    def test_sanitizes_paths(self):
        cases = {
            "src/a.py": "src/a.py",
            "./src/./a.py": "src/a.py",
            "../evil": None,
            "src/../../evil": None,
            "/etc/passwd": None,
            "": None,
            "a\\b": None,
            "a\0b": None,
            ".": None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(remote_diff.safe_relpath(raw), expected)


class PairTest(IsolatedTestCase):
    def test_pairs_delete_and_add_with_same_blob_into_rename(self):
        items = remote_diff.pair_differences([
            {"changeType": "D", "beforeBlob": {"blobId": "x1", "path": "old.txt", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "x1", "path": "new.txt", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "x2", "path": "added.txt", "mode": "100644"}},
            {"changeType": "D", "beforeBlob": {"blobId": "x3", "path": "gone.txt", "mode": "100644"}},
        ])
        pairs = [((b or {}).get("path"), (a or {}).get("path")) for b, a in items]
        self.assertEqual(pairs, [(None, "added.txt"), ("gone.txt", None), ("old.txt", "new.txt")])

    def test_modify_with_different_paths_is_a_rename(self):
        items = remote_diff.pair_differences([
            {"changeType": "M", "beforeBlob": {"blobId": "x1", "path": "a.txt"}, "afterBlob": {"blobId": "x2", "path": "b.txt"}},
        ])
        patch = remote_diff.file_patch("a.txt", "b.txt", b"one\ntwo\n", b"one\n2\n", old_id="x1", new_id="x2")
        self.assertEqual(len(items), 1)
        self.assertIn("rename from a.txt\nrename to b.txt\n", patch)
        entry = remote_diff.patch_entries(patch)[0]
        self.assertEqual((entry["old"], entry["new"], entry["status"]), ("a.txt", "b.txt", "renamed"))


class CodeCommitTest(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.make_tool("aws", FAKE_AWS)
        self.workdir = self.root / "workdir"
        self.workdir.mkdir()
        self.pr = {"host": "codecommit", "repo": "svc", "id": 5, "region": "eu-west-1", "aws_profile": "dev",
                   "base_sha": SHA_A, "head_sha": SHA_B, "merge_base": SHA_M}

    def serve(self, differences, blobs):
        self.set_canned("aws", "differences", json.dumps({"differences": differences}))
        for blob_id, data in blobs.items():
            self.set_canned("aws", f"blob-{blob_id}", b64(data))

    def scratch_repo(self, before, after):
        repo = self.make_repo("scratch", files=before)
        a = self.git(repo, "rev-parse", "HEAD").strip()
        b = self.commit_files(repo, after)
        return repo, a, b

    def differences_from_git(self, repo, a, b):
        raw = self.git(repo, "diff", "--raw", "--no-renames", "--abbrev=40", "-z", a, b)
        parts = [p for p in raw.split("\0") if p]
        differences, blobs = [], {}
        for meta, path in zip(parts[0::2], parts[1::2]):
            old_mode, new_mode, old_id, new_id, change = meta.lstrip(":").split()
            entry = {"changeType": change}
            if change != "A":
                entry["beforeBlob"] = {"blobId": old_id, "path": path, "mode": old_mode}
                blobs[old_id] = self.git_bytes(repo, "cat-file", "blob", old_id)
            if change != "D":
                entry["afterBlob"] = {"blobId": new_id, "path": path, "mode": new_mode}
                blobs[new_id] = self.git_bytes(repo, "cat-file", "blob", new_id)
            differences.append(entry)
        return differences, blobs

    def git_bytes(self, repo, *args):
        import subprocess
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout

    def test_matches_git_diff_for_every_change_kind(self):
        before = {
            "keep.txt": "same\n",
            "mod.py": "".join(f"line {i}\n" for i in range(1, 21)),
            "gone.md": "bye\n",
            "moved/old_name.txt": "pure rename content\nsecond\n",
            "tail.txt": "a\nb\nno newline",
        }
        after = {
            "mod.py": "".join(f"line {i}\n" if i not in (3, 15) else f"changed {i}\n" for i in range(1, 21)) + "extra\n",
            "gone.md": None,
            "moved/old_name.txt": None,
            "moved/new_name.txt": "pure rename content\nsecond\n",
            "new.txt": "brand\nnew\n",
            "tail.txt": "a\nB\nno newline either",
        }
        repo, a, b = self.scratch_repo(before, after)
        (repo / "img.bin").write_bytes(b"\x89PNG\0\x01\x02")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "binary")
        b = self.git(repo, "rev-parse", "HEAD").strip()
        differences, blobs = self.differences_from_git(repo, a, b)
        self.serve(differences, blobs)
        got = remote_diff.codecommit_diff(self.pr, self.workdir)
        expected = util.run_git(repo, ["diff", *util.DIFF_FLAGS, a, b])
        self.assertEqual(got["patch"], expected)
        self.assertEqual(got["too_large"], [])
        statuses = {e["new"] or e["old"]: e["status"] for e in remote_diff.patch_entries(got["patch"])}
        self.assertEqual(statuses["moved/new_name.txt"], "renamed")
        self.assertEqual(statuses["gone.md"], "deleted")
        self.assertEqual(statuses["new.txt"], "added")
        self.assertIn("\\ No newline at end of file", got["patch"])
        self.assertIn("Binary files /dev/null and b/img.bin differ", got["patch"])

    def test_get_differences_has_no_pagination_flags_and_uses_merge_base(self):
        self.serve([{"changeType": "A", "afterBlob": {"blobId": "n1", "path": "a.txt", "mode": "100644"}}], {"n1": "x\n"})
        remote_diff.codecommit_diff(self.pr, self.workdir)
        call = self.calls("aws")[0]
        self.assertEqual(call[:2], ["codecommit", "get-differences"])
        self.assertEqual(call[call.index("--before-commit-specifier") + 1], SHA_M)
        self.assertEqual(call[call.index("--after-commit-specifier") + 1], SHA_B)
        self.assertEqual(call[call.index("--region") + 1], "eu-west-1")
        self.assertEqual(call[call.index("--profile") + 1], "dev")

    def test_writes_head_versions_of_text_files_only(self):
        self.serve([
            {"changeType": "A", "afterBlob": {"blobId": "n1", "path": "src/a.txt", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n2", "path": "logo.png", "mode": "100644"}},
            {"changeType": "D", "beforeBlob": {"blobId": "o1", "path": "old.txt", "mode": "100644"}},
        ], {"n1": "hello\n", "n2": b"\0\1binary", "o1": "old\n"})
        got = remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertEqual(got["head_files"], ["src/a.txt"])
        self.assertEqual((self.workdir / "head" / "src" / "a.txt").read_text(encoding="utf-8"), "hello\n")
        self.assertFalse((self.workdir / "head" / "logo.png").exists())
        self.assertFalse((self.workdir / "head" / "old.txt").exists())

    def test_unsafe_paths_are_never_written_outside_the_workdir(self):
        self.serve([
            {"changeType": "A", "afterBlob": {"blobId": "n1", "path": "../evil", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n2", "path": "/abs/evil", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n3", "path": "ok.txt", "mode": "100644"}},
        ], {"n1": "evil\n", "n2": "evil\n", "n3": "ok\n"})
        got = remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertFalse((self.root / "evil").exists())
        self.assertFalse(Path("/abs/evil").exists())
        self.assertEqual(got["head_files"], ["ok.txt"])
        self.assertEqual(sorted(got["unsafe_paths"]), ["../evil", "/abs/evil"])
        written = [str(p.relative_to(self.workdir)) for p in self.workdir.rglob("*") if p.is_file()]
        self.assertEqual(written, [os.path.join("head", "ok.txt")])

    def test_head_caps_limit_files_and_bytes(self):
        differences = [{"changeType": "A", "afterBlob": {"blobId": f"n{i}", "path": f"f{i}.txt", "mode": "100644"}}
                       for i in range(5)]
        self.serve(differences, {f"n{i}": "x" * 10 + "\n" for i in range(5)})
        with mock.patch.object(remote_diff, "HEAD_MAX_FILES", 3):
            got = remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertEqual(len(got["head_files"]), 3)
        self.assertEqual(remote_diff.patch_stats(got["patch"]), (5, 5, 0))
        self.workdir = self.root / "workdir2"
        with mock.patch.object(remote_diff, "HEAD_MAX_BYTES", 25):
            got = remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertEqual(len(got["head_files"]), 2)

    def test_failed_or_oversized_blob_marks_file_too_large(self):
        self.serve([
            {"changeType": "M", "beforeBlob": {"blobId": "o1", "path": "big.txt", "mode": "100644"},
             "afterBlob": {"blobId": "missing", "path": "big.txt", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n2", "path": "huge.txt", "mode": "100644"}},
            {"changeType": "A", "afterBlob": {"blobId": "n3", "path": "fine.txt", "mode": "100644"}},
        ], {"o1": "old\n", "n2": "y" * 100, "n3": "ok\n"})
        with mock.patch.object(remote_diff, "BLOB_MAX_BYTES", 50):
            got = remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertEqual(sorted(got["too_large"]), ["big.txt", "huge.txt"])
        entries = {e["new"]: e for e in remote_diff.patch_entries(got["patch"])}
        self.assertEqual((entries["big.txt"]["additions"], entries["big.txt"]["deletions"]), (0, 0))
        self.assertEqual(entries["fine.txt"]["additions"], 1)
        self.assertNotIn("@@", got["patch"].split("diff --git a/fine.txt")[0])

    def test_auth_error_on_blob_is_not_hidden(self):
        self.serve([{"changeType": "A", "afterBlob": {"blobId": "n1", "path": "a.txt", "mode": "100644"}}], {})
        self.make_tool("aws", FAKE_AWS.replace(
            'fail("An error occurred (BlobIdDoesNotExistException) when calling the GetBlob operation", 255)',
            'fail("Error when retrieving token from sso: Token has expired and refresh failed", 255)'))
        with self.assertRaises(PrReviewError) as cm:
            remote_diff.codecommit_diff(self.pr, self.workdir)
        self.assertEqual(cm.exception.code, "aws_auth")


class GitHubTest(IsolatedTestCase):
    DIFF = (
        "diff --git a/src/app.py b/src/app.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        " a\n"
        "-b\n"
        "+c\n"
        "diff --git a/gone.txt b/gone.txt\n"
        "deleted file mode 100644\n"
        "index 3333333..0000000\n"
        "--- a/gone.txt\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-x\n"
        "diff --git a/logo.png b/logo.png\n"
        "index 4444444..5555555 100644\n"
        "Binary files a/logo.png and b/logo.png differ\n"
    )

    def setUp(self):
        super().setUp()
        self.make_tool("gh", FAKE_GH)
        self.workdir = self.root / "workdir"
        self.workdir.mkdir()
        self.pr = {"host": "github", "owner": "me", "repo": "proj", "id": 7, "base_sha": SHA_A, "head_sha": SHA_B,
                   "merge_base": None}
        self.set_canned("gh", "compare", json.dumps({"merge_base_commit": {"sha": SHA_M}}))

    def test_pr_diff_and_head_contents(self):
        self.set_canned("gh", "diff", self.DIFF)
        self.set_canned("gh", "content-src__app.py", json.dumps({"encoding": "base64", "content": b64("a\nc\n")}))
        got = remote_diff.build(self.pr, self.workdir)
        self.assertEqual(got["patch"], self.DIFF)
        self.assertEqual(got["too_large"], [])
        self.assertEqual(got["merge_base"], SHA_M)
        self.assertEqual(got["head_files"], ["src/app.py"])
        self.assertEqual((self.workdir / "head" / "src" / "app.py").read_text(encoding="utf-8"), "a\nc\n")
        content_calls = [c for c in self.calls("gh") if any("/contents/" in a for a in c)]
        self.assertEqual(len(content_calls), 1)
        self.assertIn(f"repos/me/proj/contents/src/app.py?ref={SHA_B}", content_calls[0])
        self.assertEqual(self.calls("gh")[0][:5], ["pr", "diff", "7", "--repo", "me/proj"])

    def test_too_large_diff_falls_back_to_file_patches(self):
        self.set_canned("gh", "diff_fail", "HTTP 406: Sorry, the diff exceeded the maximum number of lines (20000)")
        page1 = [
            {"filename": "a.txt", "status": "modified", "additions": 1, "deletions": 1, "patch": "@@ -1 +1 @@\n-x\n+y"},
            {"filename": "new.txt", "status": "added", "additions": 1, "deletions": 0, "patch": "@@ -0,0 +1 @@\n+n"},
        ]
        page2 = [
            {"filename": "cut.txt", "status": "modified", "additions": 5, "deletions": 0, "patch": "@@ -1,1 +1,6 @@\n a\n+1\n"},
            {"filename": "huge.txt", "status": "modified", "additions": 9000, "deletions": 0},
            {"filename": "img.png", "status": "added", "additions": 0, "deletions": 0},
            {"filename": "b.txt", "previous_filename": "a_old.txt", "status": "renamed", "additions": 0, "deletions": 0},
        ]
        self.set_canned("gh", "files", json.dumps(page1) + json.dumps(page2))
        got = remote_diff.build(self.pr, self.workdir)
        self.assertEqual(sorted(got["too_large"]), ["cut.txt", "huge.txt"])
        entries = {e["new"]: e for e in remote_diff.patch_entries(got["patch"])}
        self.assertEqual(set(entries), {"a.txt", "new.txt", "cut.txt", "huge.txt", "img.png", "b.txt"})
        self.assertEqual((entries["a.txt"]["additions"], entries["a.txt"]["deletions"]), (1, 1))
        self.assertEqual(entries["new.txt"]["status"], "added")
        self.assertEqual((entries["cut.txt"]["additions"], entries["huge.txt"]["additions"]), (0, 0))
        self.assertTrue(entries["img.png"]["binary"])
        self.assertEqual((entries["b.txt"]["status"], entries["b.txt"]["old"]), ("renamed", "a_old.txt"))
        self.assertTrue(any(c[:2] == ["api", "--paginate"] for c in self.calls("gh")))

    def test_other_diff_errors_propagate(self):
        self.set_canned("gh", "diff_fail", "HTTP 401: Bad credentials")
        with self.assertRaises(PrReviewError) as cm:
            remote_diff.build(self.pr, self.workdir)
        self.assertEqual(cm.exception.code, "gh_auth")

    def test_unknown_host(self):
        with self.assertRaises(PrReviewError) as cm:
            remote_diff.build({"host": "gitlab"}, self.workdir)
        self.assertEqual(cm.exception.code, "unsupported_host")


class FilePatchTest(IsolatedTestCase):
    def test_quotes_paths_like_git(self):
        repo = self.make_repo("q", files={"x": "1\n"})
        a = self.git(repo, "rev-parse", "HEAD").strip()
        b = self.commit_files(repo, {'we"ird\tname.txt': "v\n", "ünï code.txt": "u\n"})
        expected = util.run_git(repo, ["diff", *util.DIFF_FLAGS, a, b])
        ids = {p: self.git(repo, "rev-parse", f"{b}:{p}").strip() for p in ('we"ird\tname.txt', "ünï code.txt")}
        got = "".join(remote_diff.file_patch(None, p, None, data.encode(), new_mode="100644", new_id=ids[p])
                      for p, data in sorted({'we"ird\tname.txt': "v\n", "ünï code.txt": "u\n"}.items()))
        self.assertEqual(got, expected)
        self.assertEqual({e["new"] for e in remote_diff.patch_entries(got)}, set(ids))

    def test_stats(self):
        self.assertEqual(remote_diff.patch_stats(GitHubTest.DIFF), (3, 1, 2))
        self.assertEqual(remote_diff.patch_stats(""), (0, 0, 0))
