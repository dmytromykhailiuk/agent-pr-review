import unittest

from _base import IsolatedTestCase

from prreviewlib import diffparse
from prreviewlib.util import DIFF_FLAGS, run_git


class GitPatchTestCase(IsolatedTestCase):
    def patch_between(self, base_files, head_files, binary=None):
        repo = self.make_repo("repo", base_files)
        base = self.git(repo, "rev-parse", "HEAD").strip()
        for rel, content in head_files.items():
            if content is None:
                (repo / rel).unlink()
            else:
                self.write(repo / rel, content)
        for rel, data in (binary or {}).items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes(data)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "head")
        head = self.git(repo, "rev-parse", "HEAD").strip()
        return run_git(repo, ["diff", *DIFF_FLAGS, base, head])

    def by_path(self, files):
        return {f["path"]: f for f in files}


class ParsePatchTest(GitPatchTestCase):
    def test_added_file(self):
        files = self.by_path(diffparse.payload_files(self.patch_between({"a.txt": "a\n"}, {"src/new.py": "x = 1\ny = 2\n"})))
        f = files["src/new.py"]
        self.assertEqual(f["status"], "added")
        self.assertIsNone(f["old_path"])
        self.assertEqual((f["additions"], f["deletions"]), (2, 0))
        self.assertEqual(f["language"], "python")
        lines = f["hunks"][0]["lines"]
        self.assertEqual([(ln["type"], ln["old"], ln["new"], ln["text"]) for ln in lines],
                         [("add", None, 1, "x = 1"), ("add", None, 2, "y = 2")])

    def test_deleted_file(self):
        files = self.by_path(diffparse.payload_files(self.patch_between({"a.txt": "a\n", "gone.sh": "echo 1\necho 2\n"}, {"gone.sh": None})))
        f = files["gone.sh"]
        self.assertEqual(f["status"], "deleted")
        self.assertEqual(f["old_path"], "gone.sh")
        self.assertEqual((f["additions"], f["deletions"]), (0, 2))
        self.assertEqual([ln["old"] for ln in f["hunks"][0]["lines"]], [1, 2])
        self.assertTrue(all(ln["type"] == "del" and ln["new"] is None for ln in f["hunks"][0]["lines"]))

    def test_pure_rename(self):
        body = "".join(f"line {i}\n" for i in range(20))
        files = diffparse.payload_files(self.patch_between({"old/name.go": body}, {"old/name.go": None, "new/name.go": body}))
        self.assertEqual(len(files), 1)
        f = files[0]
        self.assertEqual((f["status"], f["path"], f["old_path"]), ("renamed", "new/name.go", "old/name.go"))
        self.assertEqual(f["hunks"], [])
        self.assertEqual((f["additions"], f["deletions"]), (0, 0))

    def test_rename_with_changes(self):
        body = "".join(f"line {i}\n" for i in range(20))
        files = diffparse.payload_files(self.patch_between({"a.ts": body}, {"a.ts": None, "b.ts": body.replace("line 5\n", "line five\n")}))
        f = files[0]
        self.assertEqual((f["status"], f["path"], f["old_path"]), ("renamed", "b.ts", "a.ts"))
        self.assertEqual((f["additions"], f["deletions"]), (1, 1))
        self.assertEqual(f["language"], "typescript")

    def test_binary_file(self):
        patch = self.patch_between({"a.txt": "a\n"}, {}, binary={"img/logo.png": b"\x89PNG\x00\x01\x02\x00"})
        f = self.by_path(diffparse.payload_files(patch))["img/logo.png"]
        self.assertEqual(f["status"], "binary")
        self.assertEqual(f["hunks"], [])
        self.assertFalse(f["too_large"])

    def test_no_newline_meta_line_is_kept(self):
        patch = self.patch_between({"r.md": "one\ntwo\n"}, {"r.md": "one\ntwo\nthree"})
        f = self.by_path(diffparse.payload_files(patch))["r.md"]
        lines = f["hunks"][0]["lines"]
        self.assertEqual(lines[-1], {"type": "meta", "old": None, "new": None, "text": "\\ No newline at end of file"})
        self.assertEqual((f["additions"], f["deletions"]), (1, 0))
        self.assertEqual(lines[-2]["type"], "add")
        self.assertEqual(lines[-2]["text"], "three")

    def test_modified_hunk_numbers(self):
        base = "".join(f"{i}\n" for i in range(1, 31))
        head = base.replace("15\n", "fifteen\n")
        f = diffparse.payload_files(self.patch_between({"n.txt": base}, {"n.txt": head}))[0]
        hk = f["hunks"][0]
        self.assertEqual((hk["old_start"], hk["old_lines"], hk["new_start"], hk["new_lines"]), (12, 7, 12, 7))
        self.assertTrue(hk["header"].startswith("@@ -12,7 +12,7 @@"))
        changed = [(ln["type"], ln["old"], ln["new"]) for ln in hk["lines"] if ln["type"] != "context"]
        self.assertEqual(changed, [("del", 15, None), ("add", None, 15)])

    def test_file_shape_matches_payload_contract(self):
        f = diffparse.payload_files(self.patch_between({"a.txt": "a\n"}, {"a.txt": "b\n"}))[0]
        self.assertEqual(set(f), {"id", "path", "old_path", "status", "additions", "deletions", "language",
                                  "too_large", "omitted", "hunks"})
        self.assertEqual(set(f["hunks"][0]), {"header", "old_start", "old_lines", "new_start", "new_lines", "lines"})
        self.assertEqual(set(f["hunks"][0]["lines"][0]), {"type", "old", "new", "text"})
        self.assertFalse(f["omitted"])

    def test_too_large_keeps_hunks(self):
        big = "".join(f"{i}\n" for i in range(diffparse.MAX_CHANGED_LINES + 1))
        files = self.by_path(diffparse.payload_files(self.patch_between({"a.txt": "a\n"}, {"big.txt": big, "small.txt": "s\n"})))
        self.assertTrue(files["big.txt"]["too_large"])
        self.assertEqual(files["big.txt"]["additions"], diffparse.MAX_CHANGED_LINES + 1)
        self.assertTrue(files["big.txt"]["hunks"])
        self.assertFalse(files["small.txt"]["too_large"])

    def test_paths_with_spaces_and_unicode(self):
        files = self.by_path(diffparse.payload_files(self.patch_between({"a.txt": "a\n"}, {"dir x/файл ü.txt": "hi\n"})))
        self.assertIn("dir x/файл ü.txt", files)


class HandWrittenPatchTest(unittest.TestCase):
    def test_quoted_paths(self):
        patch = (
            'diff --git "a/tab\\there.txt" "b/tab\\there.txt"\n'
            "new file mode 100644\n"
            "index 0000000..ce01362\n"
            "--- /dev/null\n"
            '+++ "b/tab\\there.txt"\n'
            "@@ -0,0 +1 @@\n"
            "+hello\n"
        )
        f = diffparse.payload_files(patch)[0]
        self.assertEqual(f["path"], "tab\there.txt")
        self.assertEqual(f["status"], "added")

    def test_empty_patch(self):
        self.assertEqual(diffparse.payload_files(""), [])
        self.assertEqual(diffparse.payload_files(None), [])

    def test_ids_are_stable_and_unique(self):
        patch = (
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-c\n+d\n"
        )
        first = diffparse.payload_files(patch)
        second = diffparse.payload_files(patch)
        self.assertEqual([f["id"] for f in first], [f["id"] for f in second])
        self.assertEqual(len({f["id"] for f in first}), 2)

    def test_language(self):
        cases = {"a/b.tsx": "typescript", "Makefile": "makefile", "Dockerfile.dev": "dockerfile",
                 "x.unknownext": "plaintext", "README": "plaintext", "conf.yml": "yaml"}
        for path, lang in cases.items():
            self.assertEqual(diffparse.language(path), lang, path)


if __name__ == "__main__":
    unittest.main()
