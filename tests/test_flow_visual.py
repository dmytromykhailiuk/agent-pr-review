import base64
import hashlib
import json
import os
from pathlib import Path

from _base import REPO
from _flow import CC_REMOTE, CC_URL, GH_URL, FlowTestCase, fixture, git_subcommand

from prreviewlib import diffparse
from prreviewlib.util import DIFF_FLAGS, run_git

VISUAL = REPO / "tests" / "fixtures" / "visual"

MODIFIED = ["src/publisher.ts", "assets/logo.png", "src/notrail.txt", "docs/user guide.md"]
DELETED = ["src/legacy.ts"]
RENAMED = {"src/old-queue.ts": "src/queue.ts"}
ADDED = ["src/retry.ts"]
EVIL = "../evil"
EVIL_FIXTURE = "evil.txt"

BASE_TREE = {p: p for p in MODIFIED + DELETED + list(RENAMED)}
HEAD_TREE = {p: p for p in MODIFIED + ADDED + list(RENAMED.values())}
HEAD_COPIES = {"src/publisher.ts", "src/retry.ts", "src/queue.ts", "src/notrail.txt", "docs/user guide.md"}

NEVER_ANYWHERE = frozenset({
    "fetch", "clone", "worktree", "checkout", "pull", "switch", "init", "config", "push", "stash", "reset",
    "restore", "commit", "merge", "rebase", "clean", "add", "rm", "mv", "branch", "tag", "update-ref",
})

AWS_SCRIPT = """
if "get-pull-request" in ARGV:
    emit("pull-request")
elif "get-differences" in ARGV:
    emit("differences")
elif "get-blob" in ARGV:
    data = canned("blob-" + ARGV[ARGV.index("--blob-id") + 1])
    if data is None:
        fail("BlobIdDoesNotExistException", 254)
    sys.stdout.write(data)
else:
    fail("unexpected aws call", 3)
"""

GH_SCRIPT = """
import urllib.parse
if ARGV[:2] == ["pr", "view"]:
    emit("view")
elif ARGV[:2] == ["pr", "diff"]:
    if canned("diff-fail"):
        fail(canned("diff-fail"), 1)
    emit("diff")
elif ARGV[:1] == ["api"]:
    target = [a for a in ARGV[1:] if not a.startswith("-")][0]
    if "/compare/" in target:
        emit("compare")
    elif "/pulls/" in target and "/files" in target:
        emit("files")
    elif "/contents/" in target:
        path = urllib.parse.unquote(target.split("/contents/", 1)[1].split("?ref=", 1)[0])
        contents = json.loads(canned("contents", "{}"))
        if path not in contents:
            fail("gh: Not Found (HTTP 404)", 1)
        sys.stdout.write(json.dumps({"encoding": "base64", "content": contents[path]}))
    else:
        fail("unexpected gh api call", 3)
else:
    fail("unexpected gh call", 3)
"""

VAULT_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-vault", "version": "0.3.4", "contract": 2, "contracts": [1, 2]}))
elif ARGV[:1] == ["resolve"]:
    emit("resolve")
"""


def read(side, rel):
    return (VISUAL / side / rel).read_bytes()


def blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def blob_ref(path, data):
    return {"blobId": blob_id(data), "path": path, "mode": "100644"}


def b64(data):
    return base64.b64encode(data).decode()


def final_message(verdict):
    return ("I read diff.patch and the head copies.\n\nOne blocking defect.\n\n```json\n"
            + json.dumps(verdict, indent=2) + "\n```\n")


def shape(files):
    return {
        f["path"]: {
            "old_path": f["old_path"], "status": f["status"], "additions": f["additions"],
            "deletions": f["deletions"],
            "hunks": [
                {"ranges": (h["old_start"], h["old_lines"], h["new_start"], h["new_lines"]),
                 "lines": [(ln["type"], ln["old"], ln["new"], ln["text"]) for ln in h["lines"]]}
                for h in f["hunks"]
            ],
        }
        for f in files
    }


class VisualCase(FlowTestCase):
    def install_aws(self, differences, blobs, pr=None):
        self.make_tool("aws", AWS_SCRIPT)
        self.set_canned("aws", "pull-request", pr or fixture("aws-get-pull-request.json"))
        self.set_canned("aws", "differences", {"differences": differences})
        for bid, data in blobs.items():
            self.set_canned("aws", f"blob-{bid}", {"blobId": bid, "content": b64(data)})

    def install_vault(self):
        self.make_tool("vault", VAULT_SCRIPT)
        self.set_canned("vault", "resolve", fixture("vault-resolve-nogit.json"))

    def install_gh(self, patch=None, diff_fail=None, files=None, contents=None, merge_base=None):
        self.make_tool("gh", GH_SCRIPT)
        self.set_canned("gh", "view", fixture("gh-pr-view.json"))
        if patch is not None:
            self.set_canned("gh", "diff", patch)
        if diff_fail:
            self.set_canned("gh", "diff-fail", diff_fail)
        if files is not None:
            self.set_canned("gh", "files", files)
        self.set_canned("gh", "contents", contents or {})
        if merge_base:
            self.set_canned("gh", "compare", {"merge_base_commit": {"sha": merge_base}})

    def codecommit_changes(self):
        blobs, differences = {}, []

        def ref(path, data):
            blobs[blob_id(data)] = data
            return blob_ref(path, data)

        for path in MODIFIED:
            differences.append({"beforeBlob": ref(path, read("base", path)),
                                "afterBlob": ref(path, read("head", path)), "changeType": "M"})
        for path in ADDED:
            differences.append({"afterBlob": ref(path, read("head", path)), "changeType": "A"})
        differences.append({"afterBlob": ref(EVIL, read("head", EVIL_FIXTURE)), "changeType": "A"})
        for path in DELETED:
            differences.append({"beforeBlob": ref(path, read("base", path)), "changeType": "D"})
        for old, new in RENAMED.items():
            differences.append({"beforeBlob": ref(old, read("base", old)), "changeType": "D"})
            differences.append({"afterBlob": ref(new, read("head", new)), "changeType": "A"})
        differences.reverse()
        return differences, blobs

    def scratch_patch(self):
        repo = self.root / "scratch-diff"
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")

        def checkout_tree(tree, side):
            for path in sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*")
                               if p.is_file() and ".git" not in p.relative_to(repo).parts):
                (repo / path).unlink()
            for path, rel in tree.items():
                target = repo / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(read(side, rel))
            self.git(repo, "add", "-A")
            self.git(repo, "commit", "-q", "--allow-empty", "-m", side)
            return self.git(repo, "rev-parse", "HEAD").strip()

        base = checkout_tree(BASE_TREE, "base")
        head = checkout_tree(HEAD_TREE, "head")
        return run_git(repo, ["diff", *DIFF_FLAGS, base, head]), base, head

    def make_clone(self, remote_url, name="pay-checkout", levels=("team", "projects")):
        clone = self.make_repo(name, {"README.md": "checkout\n", "src/app.ts": "export const app = 1;\n"},
                               remote_url=remote_url, parent=self.parent.joinpath(*levels))
        self.dirty_clone(clone, "src/app.ts")
        return clone

    def clone_calls(self, clone):
        clone = os.path.realpath(clone)
        out = []
        for call in self.git_calls():
            argv = call["argv"]
            target = os.path.realpath(call["cwd"])
            if "-C" in argv:
                target = os.path.realpath(os.path.join(target, argv[argv.index("-C") + 1]))
            if target == clone or target.startswith(clone + os.sep):
                out.append(argv)
        return out

    def assert_git_stayed_read_only(self, clones):
        for call in self.git_calls():
            self.assertNotIn(git_subcommand(call["argv"]), NEVER_ANYWHERE, call)
        for clone in clones:
            calls = self.clone_calls(clone)
            self.assertTrue(calls, f"the clone lookup never looked at {clone}")
            for argv in calls:
                sub = git_subcommand(argv)
                self.assertIn(sub, {"rev-parse", "remote"}, argv)
                if sub == "remote":
                    self.assertEqual(argv[argv.index("remote") + 1:], ["-v"], argv)
            self.assertEqual(self.git_writes_in(clone), [])

    def assert_workdir_only(self, workdir):
        self.assertEqual(workdir.parent, self.tmp / "agent-pr-review")
        self.assertFalse((workdir / "wt").exists())
        self.assertFalse((workdir / "vault").exists())
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["agent-pr-review"])
        self.assertEqual([p for p in self.root.rglob("evil*")], [])

    def head_files(self, workdir):
        head = workdir / "head"
        return {p.relative_to(head).as_posix(): p.read_bytes() for p in head.rglob("*") if p.is_file()}

    def visual_review(self, workdir, sha7):
        task = self.step("task", "visual-reviewer", "--workdir", workdir, "--json")
        self.assertEqual(task["role"], "visual-reviewer")
        self.assertEqual(task["agent"], "agent-verify-loop:verify-reviewer")
        self.assertNotIn("cwd", task)
        self.assertEqual(Path(task["task_file"]), workdir / "tasks" / "visual-reviewer.md")
        text = Path(task["task_file"]).read_text(encoding="utf-8")
        self.assertNotIn("{{", text)
        self.assertIn(str(workdir / "diff.patch"), text)
        self.assertIn(str(workdir / "head"), text)
        lowered = text.lower()
        self.assertIn("no git", lowered)
        self.assertIn("write no file", lowered)
        self.assertIn(f"(head copy: `{workdir / 'head' / 'src' / 'publisher.ts'}`)", text)

        refused = self.cli("task", "vault", "--workdir", workdir, "--json", expect=2)
        self.assertIn("visual", refused.error()["message"].lower())
        self.assertFalse((workdir / "tasks" / "vault.md").exists())

        verdict = fixture("reviewer-verdict-schema2.json")
        recorded = self.step("record", "reviewer", "--workdir", workdir, stdin=final_message(verdict))
        self.assertEqual(recorded, {"role": "reviewer", "verdict": "fail", "findings": 2})
        self.assertEqual(sorted(p.name for p in (workdir / "verdicts").iterdir()), ["reviewer.json"])

        rendered = self.step("render", "--workdir", workdir, "--json")
        html = Path(rendered["html"])
        self.assertEqual(html.parent, self.out)
        self.assertTrue(html.name.endswith(f"-{sha7}.html"), html.name)
        self.assertEqual(rendered["result"], "FAIL")
        return self.payload(html)

    def check_findings(self, payload):
        self.assertEqual(payload["result"], "FAIL")
        self.assertEqual([(r["role"], r["verdict"]) for r in payload["roles"]], [("reviewer", "FAIL")])
        by_id = {f["id"]: f for f in payload["findings"]}
        self.assertEqual(set(by_id), {"R1", "R2"})
        r1 = by_id["R1"]
        self.assertEqual((r1["file"], r1["line"], r1["blocking"]), ("src/publisher.ts", 3, True))
        self.assertEqual(r1["suggestion"], "Reset this.attempts = 0 after a successful send.")
        publisher = next(f for f in payload["files"] if f["path"] == "src/publisher.ts")
        self.assertIn(3, self.new_lines(publisher))
        self.assertEqual([s["text"] for s in payload["suggestions"]], ["Add a test for the retry reset."])

    def check_cleanup(self, workdir, clones=()):
        calls_before = len(self.git_calls())
        first = self.step("cleanup", "--workdir", workdir, "--json")
        self.assertEqual(first, {"removed_worktree": False, "removed_workdir": True})
        self.assertFalse(workdir.exists())
        second = self.step("cleanup", "--workdir", workdir, "--json")
        self.assertEqual(second, {"removed_worktree": False, "removed_workdir": False})
        self.assertEqual(len(self.git_calls()), calls_before, "cleanup ran git in visual mode")
        for clone in clones:
            self.assertEqual(self.git(clone, "worktree", "list", "--porcelain").count("worktree "), 1)


class TestVisualFlowCodeCommit(VisualCase):
    def test_clone_without_vault_chain_stays_off_the_clone_and_the_vault(self):
        differences, blobs = self.codecommit_changes()
        self.install_aws(differences, blobs)
        self.install_vault()
        clone = self.make_clone(CC_REMOTE)
        before = self.snapshot(clone)

        pr, pr_file = self.resolve(CC_URL)
        self.assertEqual((pr["mode"], pr["reason"]), ("visual", "no_vault"))
        self.assertEqual(pr["clone"], str(clone))
        self.assertEqual([c["path"] for c in pr["clones"]], [str(clone)])
        self.assertEqual(pr["vault"]["initialized"], False)
        self.assertEqual((pr["head_sha"], pr["merge_base"]), ("4" * 40, "5" * 40))
        calls_after_resolve = len(self.git_calls())

        prep = self.prepare(pr_file).json()
        self.assertEqual(prep["mode"], "visual")
        self.assertNotIn("worktree", prep)
        self.assertEqual(len(self.git_calls()), calls_after_resolve, "prepare ran git in visual mode")
        workdir = Path(prep["workdir"])
        self.assert_workdir_only(workdir)
        self.assertEqual(prep["unsafe_paths"], [EVIL])
        patch = (workdir / "diff.patch").read_text(encoding="utf-8")
        self.assertIn(f"diff --git a/{EVIL} b/{EVIL}", patch)

        listed = [argv for argv in self.calls("aws") if "get-differences" in argv]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0][listed[0].index("--before-commit-specifier") + 1], "5" * 40)
        self.assertEqual(listed[0][listed[0].index("--after-commit-specifier") + 1], "4" * 40)
        for flag in ("--next-token", "--max-results", "--starting-token"):
            self.assertNotIn(flag, listed[0])

        copies = self.head_files(workdir)
        self.assertEqual(set(copies), HEAD_COPIES)
        for rel, data in copies.items():
            self.assertEqual(data, read("head", rel), rel)

        payload = self.visual_review(workdir, "4444444")
        self.assertEqual((payload["pr"]["mode"], payload["pr"]["reason"]), ("visual", "no_vault"))
        self.check_findings(payload)

        git_patch, _, _ = self.scratch_patch()
        expected = shape(diffparse.payload_files(git_patch))
        got = shape(payload["files"])
        self.assertEqual(set(got), set(expected) | {EVIL})
        evil = got.pop(EVIL)
        self.assertEqual((evil["status"], evil["old_path"], evil["additions"]), ("added", None, 1))
        self.assertEqual(got, expected)

        self.assertEqual(
            {p: (f["status"], f["old_path"]) for p, f in got.items()},
            {
                "src/publisher.ts": ("modified", "src/publisher.ts"),
                "src/retry.ts": ("added", None),
                "src/legacy.ts": ("deleted", "src/legacy.ts"),
                "src/queue.ts": ("renamed", "src/old-queue.ts"),
                "assets/logo.png": ("binary", "assets/logo.png"),
                "src/notrail.txt": ("modified", "src/notrail.txt"),
                "docs/user guide.md": ("modified", "docs/user guide.md"),
            },
        )
        self.assertEqual(len(got["src/publisher.ts"]["hunks"]), 2)
        self.assertEqual(got["src/queue.ts"]["hunks"], [])
        self.assertEqual(got["assets/logo.png"]["hunks"], [])
        self.assertTrue(any(t == "meta" for h in got["src/notrail.txt"]["hunks"] for t, *_ in h["lines"]))

        self.check_cleanup(workdir, [clone])
        self.assertEqual(self.snapshot(clone), before)
        self.assert_git_stayed_read_only([clone])
        self.assertEqual([argv for argv in self.calls("vault") if argv[0] != "version"],
                         [["resolve", "--cwd", str(clone)]])
        self.assertEqual(self.workdirs(), [])

    def test_head_copies_stop_at_sixty_files(self):
        files = {f"gen/f{n:02d}.ts": f"export const v{n} = {n};\n".encode() for n in range(65)}
        blobs = {blob_id(data): data for data in files.values()}
        differences = [{"afterBlob": blob_ref(path, data), "changeType": "A"} for path, data in files.items()]
        self.install_aws(differences, blobs)

        pr, pr_file = self.resolve(CC_URL)
        self.assertEqual((pr["mode"], pr["reason"]), ("visual", "no_clone"))
        prep = self.prepare(pr_file).json()
        workdir = Path(prep["workdir"])
        self.assertEqual(prep["files"], 65)
        self.assertEqual(prep["head_files"], 60)
        self.assertEqual(set(self.head_files(workdir)), {f"gen/f{n:02d}.ts" for n in range(60)})
        self.assertEqual(len(parse_files(workdir)), 65)

    def test_head_copies_stop_at_one_and_a_half_megabytes(self):
        files = {}
        for k in range(3):
            lines = (f"file{k} line {i:05d} " + "x" * 80 for i in range(6000))
            files[f"big/part{k}.txt"] = "".join(line[:99] + "\n" for line in lines).encode()
        blobs = {blob_id(data): data for data in files.values()}
        differences = [{"afterBlob": blob_ref(path, data), "changeType": "A"} for path, data in files.items()]
        self.install_aws(differences, blobs)

        _, pr_file = self.resolve(CC_URL)
        prep = self.prepare(pr_file).json()
        copies = self.head_files(Path(prep["workdir"]))
        self.assertEqual(set(copies), {"big/part0.txt", "big/part1.txt"})
        self.assertLessEqual(sum(len(d) for d in copies.values()), 1536 * 1024)
        self.assertEqual(prep["files"], 3)
        self.assertEqual(prep["too_large"], [])

    def test_a_blob_that_cannot_be_read_marks_the_file_too_large(self):
        differences, blobs = self.codecommit_changes()
        missing = blob_id(read("head", "src/retry.ts"))
        blobs.pop(missing)
        self.install_aws(differences, blobs)

        _, pr_file = self.resolve(CC_URL)
        prep = self.prepare(pr_file).json()
        self.assertEqual(prep["too_large"], ["src/retry.ts"])
        self.assertNotIn("src/retry.ts", self.head_files(Path(prep["workdir"])))
        self.record_reviewer(Path(prep["workdir"]))
        rendered = self.step("render", "--workdir", prep["workdir"], "--json")
        payload = self.payload(rendered["html"])
        retry = next(f for f in payload["files"] if f["path"] == "src/retry.ts")
        self.assertTrue(retry["too_large"])
        self.assertEqual(retry["hunks"], [])

    def record_reviewer(self, workdir):
        self.step("record", "reviewer", "--workdir", workdir,
                  stdin=final_message(fixture("reviewer-verdict-schema2.json")))


def parse_files(workdir):
    return diffparse.payload_files((workdir / "diff.patch").read_text(encoding="utf-8"))


class TestVisualFlowGitHub(VisualCase):
    def contents_for(self, paths):
        return {path: b64(read("head", HEAD_TREE[path])) for path in paths}

    def other_clone(self):
        return self.make_clone("https://github.com/acme/other-service.git", name="other-service",
                               levels=("misc",))

    def test_no_clone_chain_uses_gh_pr_diff(self):
        git_patch, base, head = self.scratch_patch()
        self.install_gh(patch=git_patch, merge_base=base, contents=self.contents_for(sorted(HEAD_COPIES)))
        unrelated = self.other_clone()
        before = self.snapshot(unrelated)

        pr, pr_file = self.resolve(GH_URL)
        self.assertEqual((pr["mode"], pr["reason"], pr["clone"], pr["clones"]), ("visual", "no_clone", None, []))
        self.assertIsNone(pr["merge_base"])
        calls_after_resolve = len(self.git_calls())

        prep = self.prepare(pr_file).json()
        self.assertEqual(prep["mode"], "visual")
        self.assertEqual(len(self.git_calls()), calls_after_resolve, "prepare ran git in visual mode")
        workdir = Path(prep["workdir"])
        self.assert_workdir_only(workdir)
        self.assertEqual(json.loads((workdir / "pr.json").read_text(encoding="utf-8"))["merge_base"], base)
        self.assertEqual((workdir / "diff.patch").read_text(encoding="utf-8"), git_patch)
        self.assertEqual(prep["too_large"], [])

        gh_calls = self.calls("gh")
        self.assertIn(["pr", "diff", "7", "--repo", "acme/payments", "--color", "never"], gh_calls)
        self.assertFalse([c for c in gh_calls if c[:1] == ["api"] and "/pulls/" in " ".join(c)])
        copies = self.head_files(workdir)
        self.assertEqual(set(copies), HEAD_COPIES)
        for rel, data in copies.items():
            self.assertEqual(data, read("head", rel), rel)

        payload = self.visual_review(workdir, "2222222")
        self.assertEqual((payload["pr"]["mode"], payload["pr"]["reason"]), ("visual", "no_clone"))
        self.check_findings(payload)
        self.assertEqual(shape(payload["files"]), shape(diffparse.payload_files(git_patch)))
        self.assertEqual({f["path"]: f["status"] for f in payload["files"]}["src/queue.ts"], "renamed")

        self.check_cleanup(workdir)
        self.assertEqual(self.snapshot(unrelated), before)
        self.assert_git_stayed_read_only([unrelated])
        self.assertEqual(self.calls("vault"), [])
        self.assertEqual(self.workdirs(), [])

    def test_too_large_diff_falls_back_to_the_files_api(self):
        files = fixture("gh-pulls-files.json")
        files.append({
            "sha": "0" * 40, "filename": "src/big.ts", "status": "modified", "additions": 4000, "deletions": 10,
            "changes": 4010,
        })
        contents = {
            "src/publisher.ts": b64(b"export class Publisher {\n  attempts = 0;\n  max = 3;\n}\n"),
            "src/queue.ts": b64(read("head", "src/queue.ts")),
        }
        self.install_gh(diff_fail="HTTP 406: Sorry, the diff exceeded the maximum number of lines (20000)",
                        files=files, contents=contents, merge_base="9" * 40)
        unrelated = self.other_clone()
        before = self.snapshot(unrelated)

        pr, pr_file = self.resolve(GH_URL)
        self.assertEqual((pr["mode"], pr["reason"]), ("visual", "no_clone"))
        prep = self.prepare(pr_file).json()
        workdir = Path(prep["workdir"])
        self.assert_workdir_only(workdir)
        self.assertEqual(prep["files"], 4)
        self.assertEqual(prep["too_large"], ["src/big.ts"])

        gh_calls = [" ".join(c) for c in self.calls("gh")]
        self.assertTrue(any("pulls/7/files" in c and "--paginate" in c for c in gh_calls), gh_calls)
        self.assertFalse(any("/contents/src/big.ts" in c or "/contents/assets/logo.png" in c for c in gh_calls))
        self.assertEqual(set(self.head_files(workdir)), {"src/publisher.ts", "src/queue.ts"})

        payload = self.visual_review(workdir, "2222222")
        by_path = {f["path"]: f for f in payload["files"]}
        self.assertEqual(set(by_path), {"src/publisher.ts", "src/queue.ts", "assets/logo.png", "src/big.ts"})
        self.assertTrue(by_path["src/big.ts"]["too_large"])
        self.assertEqual(by_path["src/big.ts"]["hunks"], [])
        for path in ("src/publisher.ts", "src/queue.ts", "assets/logo.png"):
            self.assertFalse(by_path[path]["too_large"], path)
        self.assertEqual((by_path["src/queue.ts"]["status"], by_path["src/queue.ts"]["old_path"]),
                         ("renamed", "src/old-queue.ts"))
        self.assertEqual(by_path["assets/logo.png"]["status"], "binary")
        self.assertEqual((by_path["src/publisher.ts"]["additions"], by_path["src/publisher.ts"]["deletions"]), (2, 1))
        self.check_findings(payload)

        self.check_cleanup(workdir)
        self.assertEqual(self.snapshot(unrelated), before)
        self.assert_git_stayed_read_only([unrelated])
        self.assertEqual(self.calls("vault"), [])
        self.assertTrue((self.out / "payments-pr-7-2222222.html").is_file())
