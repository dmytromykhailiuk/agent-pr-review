import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _base import REPO, IsolatedTestCase

from prreviewlib import discover, prepare, verdict

FIXTURES = REPO / "tests" / "fixtures" / "contracts"
NPM_PACKAGES = Path("/Users/dmitromykhailiuk/Desktop/npm-packages")
AVL = Path(os.environ.get("AGENT_PR_REVIEW_TEST_AVL") or NPM_PACKAGES / "agent-verify-loop")
AVL_LIB = AVL / "skills" / "verify-loop" / "lib"
REVIEWER_SCHEMA = AVL / "skills" / "verify-loop" / "schema" / "reviewer.schema.json"
JUDGE_SCHEMA = AVL / "skills" / "verify-loop" / "schema" / "judge.schema.json"
REAL_ENV = dict(os.environ)


def _live(finder):
    try:
        return finder()
    except Exception:
        return None


LIVE_VAULT = _live(discover.find_vault)
LIVE_VLOOP = _live(discover.find_vloop)

PR_KEYS = {
    "contract", "url", "host", "owner", "repo", "id", "region", "aws_profile", "title", "description", "author",
    "base_ref", "head_ref", "base_fetch_ref", "head_fetch_ref", "base_sha", "head_sha", "merge_base", "clones",
    "clone", "vault", "mode", "reason", "tools",
}
GH_URL = "https://github.com/acme/payments/pull/7"
CC_URL = ("https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/payments-service/"
          "pull-requests/123/changes?region=eu-west-1")
GH_REMOTE = "https://github.com/acme/payments.git"
CC_REMOTE = "https://git-codecommit.eu-west-1.amazonaws.com/v1/repos/payments-service"
NO_PAGING = ("--next-token", "--max-results", "--starting-token")

VLOOP_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-verify-loop", "version": "0.5.3", "contract": 1}))
    sys.exit(0)
if ARGV[:1] == ["findings"]:
    emit("findings")
    sys.exit(0)
fail("unexpected vloop call", 3)
"""

VAULT_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-vault", "version": "0.3.4", "contract": 2, "contracts": [1, 2]}))
elif ARGV[:1] == ["resolve"]:
    emit("resolve")
elif ARGV[:1] == ["guardrails"]:
    emit("guardrails")
elif ARGV[:1] == ["covering"]:
    emit("covering")
else:
    fail("unexpected vault call", 3)
"""

GH_SCRIPT = """
if ARGV[:2] == ["pr", "view"]:
    emit("view")
    sys.exit(0)
fail("unexpected gh call", 3)
"""

AWS_SCRIPT = """
if "get-pull-request" in ARGV:
    emit("pull-request")
elif "get-differences" in ARGV:
    emit("differences")
elif "get-blob" in ARGV:
    blob = ARGV[ARGV.index("--blob-id") + 1]
    sys.stdout.write(json.dumps({"content": canned("blob-" + blob, "")}))
else:
    fail("unexpected aws call", 3)
"""

PATCH = """diff --git a/src/publisher.ts b/src/publisher.ts
index 1111111..2222222 100644
--- a/src/publisher.ts
+++ b/src/publisher.ts
@@ -1,3 +1,4 @@
 export class Publisher {
-  attempts = 3;
+  attempts = 0;
+  max = 3;
 }
"""


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def assert_contains(case, actual, expected, path="$"):
    if isinstance(expected, dict):
        case.assertIsInstance(actual, dict, path)
        for key, value in expected.items():
            case.assertIn(key, actual, f"{path}.{key}")
            assert_contains(case, actual[key], value, f"{path}.{key}")
    elif isinstance(expected, list):
        case.assertIsInstance(actual, list, path)
        case.assertEqual(len(actual), len(expected), path)
        for i, (a, e) in enumerate(zip(actual, expected)):
            assert_contains(case, a, e, f"{path}[{i}]")
    else:
        case.assertEqual(actual, expected, path)


def schema_errors(schema, value, path="$"):
    errors = []
    types = schema.get("type")
    if types is not None:
        names = types if isinstance(types, list) else [types]
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
        }
        if not any(checks[n](value) for n in names):
            return [f"{path}: expected {names}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match {schema['pattern']}")
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10 ** 9):
            errors.append(f"{path}: length {len(value)} out of range")
    if isinstance(value, int) and not isinstance(value, bool) and value < schema.get("minimum", value):
        errors.append(f"{path}: {value} below minimum")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required {key!r}")
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                errors += schema_errors(sub, value[key], f"{path}.{key}")
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", 10 ** 9) or len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: {len(value)} items out of range")
        if "items" in schema:
            for i, item in enumerate(value):
                errors += schema_errors(schema["items"], item, f"{path}[{i}]")
    return errors


class ContractCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "out"

    def fake_vloop(self, judge):
        self.make_tool("vloop", VLOOP_SCRIPT)
        self.set_canned("vloop", "findings", json.dumps(judge))

    def fake_vault(self, resolve=None, guardrails="", covering=""):
        self.make_tool("vault", VAULT_SCRIPT)
        if resolve is not None:
            self.set_canned("vault", "resolve", json.dumps(resolve))
        self.set_canned("vault", "guardrails", guardrails)
        self.set_canned("vault", "covering", covering)

    def fake_gh(self, view):
        self.make_tool("gh", GH_SCRIPT)
        self.set_canned("gh", "view", json.dumps(view))

    def fake_aws(self, pull_request=None, differences=None, blobs=None):
        self.make_tool("aws", AWS_SCRIPT)
        if pull_request is not None:
            self.set_canned("aws", "pull-request", json.dumps(pull_request))
        if differences is not None:
            self.set_canned("aws", "differences", json.dumps(differences))
        for blob_id, data in (blobs or {}).items():
            self.set_canned("aws", f"blob-{blob_id}", base64.b64encode(data).decode("ascii"))

    def cli(self, *args, stdin=None):
        res = self.run_cli(*args, stdin=stdin)
        self.assertEqual(res.returncode, 0, f"{args}: {res.stderr}")
        return res.json()

    def pr(self, **over):
        pr = {
            "contract": 1, "url": GH_URL, "host": "github", "owner": "acme", "repo": "payments", "id": 7,
            "region": None, "aws_profile": None, "title": "Add publish retry", "description": "d",
            "author": "octocat", "base_ref": "main", "head_ref": "feature/retry", "base_fetch_ref": "main",
            "head_fetch_ref": "pull/7/head", "base_sha": "1" * 40, "head_sha": "2" * 40, "merge_base": "1" * 40,
            "clones": [], "clone": None, "vault": {"initialized": True, "vault_dir": "/v", "slug": "payments"},
            "mode": "local", "reason": "ok", "tools": {"vloop": None, "vault": None},
        }
        pr.update(over)
        return pr

    def workdir(self, pr=None, patch=PATCH):
        wd = self.root / "wd"
        wd.mkdir(exist_ok=True)
        self.write(wd / "pr.json", json.dumps(pr or self.pr()))
        self.write(wd / "diff.patch", patch)
        return wd

    def vault_verdict(self, verdict="pass", findings=()):
        return {"schema": 2, "role": "vault", "verdict": verdict, "summary": "vault summary",
                "findings": list(findings), "suggestions": []}

    def record_vault(self, wd, verdict):
        message = f"Checked the diff against the vault.\n\n```json\n{json.dumps(verdict)}\n```\n"
        return self.cli("record", "vault", "--workdir", wd, "--json", stdin=message)

    def render(self, wd, run_id="20261209-101500-payments-7c1e"):
        res = self.cli("render", "--workdir", wd, "--vloop-run", run_id, "--out", self.out, "--json")
        html = Path(res["html"]).read_text(encoding="utf-8")
        match = re.search(r'<script id="apr-data">const DATA = (.*?);</script>', html, re.S)
        self.assertIsNotNone(match)
        return res, json.loads(match.group(1))


class FixtureFilesTest(unittest.TestCase):
    NAMES = (
        "vloop-judge-standalone-fail", "vloop-judge-standalone-pass", "reviewer-verdict-schema2",
        "vault-resolve-initialized", "vault-resolve-nogit", "vault-guardrails", "vault-covering", "gh-pr-view",
        "gh-pulls-files", "aws-get-pull-request", "aws-get-differences",
    )

    def readme_rows(self):
        readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
        return {name: next((line for line in readme.splitlines() if line.startswith(f"| `{name}.json`")), "")
                for name in self.NAMES}

    def test_every_fixture_is_valid_json_and_has_a_readme_row_with_a_producer(self):
        for name, row in self.readme_rows().items():
            with self.subTest(name):
                json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
                cells = [c.strip() for c in row.strip().strip("|").split("|")]
                self.assertEqual(len(cells), 3, f"no README row for {name}")
                self.assertTrue(cells[1] and cells[2])

    def test_vloop_and_vault_fixtures_name_a_producer_file_and_line(self):
        for name in self.NAMES[:7]:
            with self.subTest(name):
                self.assertRegex(self.readme_rows()[name], r"(agent-verify-loop|agent-vault)/\S+\.(py|json)(:\d+)?")
                self.assertRegex(self.readme_rows()[name], r"\.py:\d+")

    def test_the_two_vault_resolve_fixtures_share_one_key_set(self):
        self.assertEqual(set(fixture("vault-resolve-initialized.json")), set(fixture("vault-resolve-nogit.json")))

    def test_aws_get_differences_fixture_is_the_merged_unpaginated_response(self):
        data = fixture("aws-get-differences.json")
        self.assertNotIn("NextToken", data)
        self.assertEqual({d["changeType"] for d in data["differences"]}, {"A", "M", "D"})


class RenderVloopContractTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.wd = self.workdir()

    def render_judge(self, judge, vault_verdict=None):
        self.fake_vloop(judge)
        self.record_vault(self.wd, vault_verdict or self.vault_verdict())
        return self.render(self.wd)

    def test_fail_fixture_gives_uppercase_fail_and_blocking_counts_from_roles(self):
        judge = fixture("vloop-judge-standalone-fail.json")
        self.assertEqual(judge["result"], "fail")
        res, payload = self.render_judge(judge)
        self.assertEqual(res["result"], "FAIL")
        self.assertEqual(payload["result"], "FAIL")
        self.assertEqual(res["counts"]["blocking"], sum(r["blocking"] for r in judge["roles"].values()))
        self.assertEqual(res["counts"]["minor"], sum(r["minor"] for r in judge["roles"].values()))
        self.assertEqual(res["counts"]["findings"], len(judge["findings"]))
        self.assertEqual(res["counts"]["suggestions"], len(judge["suggestions"]))

    def test_every_vloop_finding_reaches_the_payload_with_its_own_fields(self):
        judge = fixture("vloop-judge-standalone-fail.json")
        _, payload = self.render_judge(judge)
        got = {(f["role"], f["id"]): f for f in payload["findings"]}
        self.assertEqual(set(got), {(f["role"], f["id"]) for f in judge["findings"]})
        for f in judge["findings"]:
            with self.subTest(finding=f["id"]):
                p = got[(f["role"], f["id"])]
                self.assertEqual(p["severity"], f["severity"])
                self.assertEqual(p["blocking"], f["blocking"])
                self.assertEqual(p["downgraded_from"], f["downgraded_from"])
                self.assertEqual(p["file"], f["file"] or None)
                self.assertEqual(p["line"], f["line"])
                self.assertEqual(p["title"], f["title"])
                self.assertEqual(p["suggestion"], f["suggestion"])
                self.assertTrue(p["problem"].startswith(f["problem"]))

    def test_blocker_with_location_and_suggestion(self):
        _, payload = self.render_judge(fixture("vloop-judge-standalone-fail.json"))
        r1 = next(f for f in payload["findings"] if f["id"] == "R1")
        self.assertEqual((r1["role"], r1["severity"], r1["blocking"]), ("reviewer", "blocker", True))
        self.assertEqual((r1["file"], r1["line"]), ("src/publisher.ts", 3))
        self.assertEqual(r1["suggestion"], "Reset this.attempts = 0 after a successful send.")
        self.assertIn("Scenario:", r1["problem"])

    def test_downgraded_finding_keeps_the_original_severity_note(self):
        _, payload = self.render_judge(fixture("vloop-judge-standalone-fail.json"))
        by_id = {f["id"]: f for f in payload["findings"]}
        self.assertEqual((by_id["R2"]["severity"], by_id["R2"]["downgraded_from"], by_id["R2"]["blocking"]),
                         ("minor", "major", False))
        self.assertEqual((by_id["PF2"]["severity"], by_id["PF2"]["downgraded_from"], by_id["PF2"]["blocking"]),
                         ("minor", "major", False))

    def test_role_counts_come_from_blocking_and_minor_not_from_severity(self):
        judge = fixture("vloop-judge-standalone-fail.json")
        duplicate = next(f for f in judge["findings"] if f["id"] == "R4")
        self.assertEqual((duplicate["severity"], duplicate["blocking"], duplicate["duplicate_of"]),
                         ("major", False, "SC1"))
        _, payload = self.render_judge(judge)
        roles = {r["role"]: r for r in payload["roles"]}
        for role, info in judge["roles"].items():
            with self.subTest(role=role):
                self.assertEqual(roles[role]["counts"], {"blocking": info["blocking"], "minor": info["minor"]})
                self.assertEqual(roles[role]["verdict"], info["state"].upper())
                self.assertEqual(roles[role]["advisory"], bool(info.get("advisory")))
        self.assertEqual(roles["reviewer"]["counts"]["blocking"], 1)
        r4 = next(f for f in payload["findings"] if f["id"] == "R4")
        self.assertEqual((r4["severity"], r4["blocking"]), ("major", False))

    def test_suggestions_keep_role_id_text_and_anchor(self):
        judge = fixture("vloop-judge-standalone-fail.json")
        _, payload = self.render_judge(judge)
        got = [(s["role"], s["id"], s["text"], s["file"], s["line"]) for s in payload["suggestions"]]
        want = [(s["role"], s["id"], s["text"], s["file"], s["line"]) for s in judge["suggestions"]]
        self.assertEqual(got, want)
        self.assertTrue(want)

    def test_role_order_follows_roles_order(self):
        judge = fixture("vloop-judge-standalone-fail.json")
        _, payload = self.render_judge(judge)
        self.assertEqual([r["role"] for r in payload["roles"] if r["role"] != "vault"], judge["roles_order"])

    def test_pass_fixture_gives_uppercase_pass(self):
        judge = fixture("vloop-judge-standalone-pass.json")
        self.assertEqual(judge["result"], "pass")
        res, payload = self.render_judge(judge)
        self.assertEqual(res["result"], "PASS")
        self.assertEqual(payload["result"], "PASS")
        self.assertEqual(res["counts"]["blocking"], 0)
        self.assertFalse(any(f["blocking"] for f in payload["findings"]))
        self.assertEqual({(f["role"], f["id"]) for f in payload["findings"]}, {("reviewer", "R1"), ("perf", "PF1")})

    def test_advisory_perf_finding_never_fails_the_result(self):
        judge = fixture("vloop-judge-standalone-pass.json")
        self.assertTrue(judge["roles"]["perf"]["advisory"])
        res, payload = self.render_judge(judge)
        perf = next(r for r in payload["roles"] if r["role"] == "perf")
        self.assertEqual((perf["advisory"], perf["counts"]), (True, {"blocking": 0, "minor": 1}))
        self.assertEqual(res["result"], "PASS")

    def test_advisory_perf_that_vloop_could_not_judge_does_not_fail_the_result(self):
        judge = fixture("vloop-judge-standalone-pass.json")
        judge["roles"]["perf"].update(state="inconclusive", reasons=["agent timed out"])
        res, _ = self.render_judge(judge)
        self.assertEqual(res["result"], "PASS")

    def test_vault_blocker_fails_the_result_even_when_vloop_passes(self):
        blocker = {"id": "V1", "severity": "blocker", "confidence": "high", "category": "convention",
                   "title": "Retry counter not reset", "problem": "Violates the retry policy.",
                   "file": "src/publisher.ts", "line": 2, "fix": "Reset it.",
                   "guardrail_ref": "[[payments/conventions/retry-policy]]"}
        res, payload = self.render_judge(fixture("vloop-judge-standalone-pass.json"),
                                         self.vault_verdict("fail", [blocker]))
        self.assertEqual(res["result"], "FAIL")
        v1 = next(f for f in payload["findings"] if f["id"] == "V1")
        self.assertEqual((v1["role"], v1["blocking"], v1["suggestion"]), ("vault", True, "Reset it."))
        self.assertIn("payments/conventions/retry-policy", v1["problem"])

    def test_a_missing_vault_verdict_makes_the_result_inconclusive(self):
        self.fake_vloop(fixture("vloop-judge-standalone-pass.json"))
        res, _ = self.render(self.wd)
        self.assertEqual(res["result"], "INCONCLUSIVE")


class RecordContractTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.wd = self.workdir()

    def test_record_reviewer_accepts_the_schema2_fixture_unchanged(self):
        verdict = fixture("reviewer-verdict-schema2.json")
        res = self.cli("record", "reviewer", "--workdir", self.wd, "--json",
                       stdin=json.dumps(verdict))
        self.assertEqual(res, {"role": "reviewer", "verdict": "fail", "findings": 2})
        stored = json.loads((self.wd / "verdicts" / "reviewer.json").read_text(encoding="utf-8"))
        assert_contains(self, stored, verdict)
        self.assertEqual(stored["unknown_extra_field"], {"kept": True})
        self.assertEqual(stored["findings"][0]["suggestion"], "Reset this.attempts = 0 after a successful send.")
        self.assertEqual(stored["findings"][0]["guardrail_ref"], "[[conventions/retry-policy]]")
        self.assertNotIn("fix", stored["findings"][0])

    def test_record_reviewer_accepts_the_fixture_inside_a_final_message(self):
        verdict = fixture("reviewer-verdict-schema2.json")
        message = f"I reviewed diff.patch.\n\n```json\n{json.dumps(verdict, indent=2)}\n```\n"
        res = self.cli("record", "reviewer", "--workdir", self.wd, "--json", stdin=message)
        self.assertEqual(res["findings"], 2)

    def test_record_reviewer_reads_the_fixture_from_a_file(self):
        res = self.cli("record", "reviewer", "--workdir", self.wd, "--file", FIXTURES / "reviewer-verdict-schema2.json",
                       "--json")
        self.assertEqual(res["verdict"], "fail")

    def test_record_vault_accepts_a_vault_verdict_with_v_ids(self):
        verdict = fixture("reviewer-verdict-schema2.json")
        verdict["role"] = "vault"
        for i, f in enumerate(verdict["findings"], 1):
            f["id"] = f"V{i}"
        res = self.record_vault(self.wd, verdict)
        self.assertEqual(res, {"role": "vault", "verdict": "fail", "findings": 2})
        stored = json.loads((self.wd / "verdicts" / "vault.json").read_text(encoding="utf-8"))
        self.assertEqual([f["id"] for f in stored["findings"]], ["V1", "V2"])
        self.assertEqual(stored["findings"][0]["guardrail_ref"], "[[conventions/retry-policy]]")

    def test_record_rejects_a_verdict_without_schema_required_fields(self):
        verdict = fixture("reviewer-verdict-schema2.json")
        del verdict["findings"][0]["confidence"]
        res = self.run_cli("record", "reviewer", "--workdir", self.wd, "--json", stdin=json.dumps(verdict))
        self.assertEqual(res.returncode, 2)
        self.assertEqual(res.error()["error"], "bad_verdict")


class ResolveContractTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.fake_gh(fixture("gh-pr-view.json"))
        self.fake_vloop(fixture("vloop-judge-standalone-pass.json"))
        self.parent = self.work / "projects" / "team"

    def test_initialized_vault_resolve_gives_local_mode(self):
        clone = self.make_repo("payments-clone", remote_url=GH_REMOTE, parent=self.parent)
        self.fake_vault(resolve=fixture("vault-resolve-initialized.json"))
        pr = self.cli("resolve", GH_URL, "--cwd", clone, "--json")
        self.assertEqual((pr["mode"], pr["reason"], pr["clone"]), ("local", "ok", str(clone)))
        self.assertEqual(pr["vault"], {"initialized": True, "vault_dir": "/home/dev/claude-vault/payments",
                                       "slug": "payments"})
        self.assertTrue(pr["tools"]["vault"] and pr["tools"]["vloop"])

    def test_non_git_vault_resolve_gives_visual_no_vault(self):
        clone = self.make_repo("payments-clone", remote_url=GH_REMOTE, parent=self.parent)
        self.fake_vault(resolve=fixture("vault-resolve-nogit.json"))
        pr = self.cli("resolve", GH_URL, "--cwd", clone, "--json")
        self.assertEqual((pr["mode"], pr["reason"]), ("visual", "no_vault"))
        self.assertEqual(pr["vault"], {"initialized": False, "vault_dir": None, "slug": None})

    def test_github_pr_json_has_the_contract_keys_and_the_right_source_fields(self):
        self.fake_vault(resolve=fixture("vault-resolve-nogit.json"))
        view = fixture("gh-pr-view.json")
        pr = self.cli("resolve", GH_URL, "--cwd", self.work, "--json")
        self.assertEqual(set(pr), PR_KEYS)
        self.assertEqual((pr["mode"], pr["reason"]), ("visual", "no_clone"))
        self.assertEqual(pr["head_sha"], view["headRefOid"])
        self.assertEqual(pr["base_sha"], view["baseRefOid"])
        self.assertEqual((pr["base_ref"], pr["head_ref"]), (view["baseRefName"], view["headRefName"]))
        self.assertEqual((pr["base_fetch_ref"], pr["head_fetch_ref"]), ("main", "pull/7/head"))
        self.assertEqual((pr["title"], pr["description"], pr["author"]), (view["title"], view["body"], "octocat"))
        self.assertIsNone(pr["merge_base"])
        self.assertEqual((pr["host"], pr["owner"], pr["repo"], pr["id"]), ("github", "acme", "payments", 7))
        argv = self.calls("gh")[0]
        self.assertEqual(argv[:2], ["pr", "view"])
        self.assertEqual(argv[argv.index("--repo") + 1], "acme/payments")

    def test_codecommit_pr_json_takes_shas_and_refs_from_pull_request_targets(self):
        self.fake_aws(pull_request=fixture("aws-get-pull-request.json"))
        self.fake_vault(resolve=fixture("vault-resolve-nogit.json"))
        target = fixture("aws-get-pull-request.json")["pullRequest"]["pullRequestTargets"][0]
        pr = self.cli("resolve", CC_URL, "--cwd", self.work, "--json")
        self.assertEqual(set(pr), PR_KEYS)
        self.assertEqual(pr["head_sha"], target["sourceCommit"])
        self.assertEqual(pr["base_sha"], target["destinationCommit"])
        self.assertEqual(pr["merge_base"], target["mergeBase"])
        self.assertEqual((pr["head_fetch_ref"], pr["base_fetch_ref"]),
                         (target["sourceReference"], target["destinationReference"]))
        self.assertEqual((pr["head_ref"], pr["base_ref"]), ("feature/retry", "main"))
        self.assertEqual(pr["author"], "alice.smith")
        self.assertEqual((pr["host"], pr["repo"], pr["id"], pr["region"]), ("codecommit", "payments-service", 123,
                                                                           "eu-west-1"))
        argv = self.calls("aws")[0]
        self.assertEqual(argv[:2], ["codecommit", "get-pull-request"])
        self.assertEqual(argv[argv.index("--pull-request-id") + 1], "123")
        self.assertEqual(argv[argv.index("--region") + 1], "eu-west-1")

    def test_codecommit_clone_without_a_vault_is_visual(self):
        clone = self.make_repo("cc-clone", remote_url=CC_REMOTE, parent=self.parent)
        self.fake_aws(pull_request=fixture("aws-get-pull-request.json"))
        self.fake_vault(resolve=fixture("vault-resolve-nogit.json"))
        pr = self.cli("resolve", CC_URL, "--cwd", clone, "--json")
        self.assertEqual((pr["mode"], pr["reason"], pr["clone"]), ("visual", "no_vault", str(clone)))


class PrepareContractTest(ContractCase):
    def test_visual_codecommit_prepare_asks_get_differences_once_without_paging_flags(self):
        contents = {
            ("M", "before"): b"export class Publisher {\n  a = 1;\n  b = 2;\n}\n",
            ("M", "after"): b"export class Publisher {\n  a = 1;\n  b = 3;\n}\n",
            ("A", "src/retry.ts"): b"export const retry = 3;\n",
            ("D", "src/legacy.ts"): b"legacy\n",
            ("D", "src/old-queue.ts"): b"queue\nv1\n",
        }
        blobs = {}
        for diff in fixture("aws-get-differences.json")["differences"]:
            before, after, change = diff.get("beforeBlob"), diff.get("afterBlob"), diff["changeType"]
            if change == "M":
                blobs[before["blobId"]] = contents[("M", "before")]
                blobs[after["blobId"]] = contents[("M", "after")]
            elif change == "A":
                blobs.setdefault(after["blobId"], contents.get(("A", after["path"]), b"queue\nv1\n"))
            else:
                blobs[before["blobId"]] = contents[("D", before["path"])]
        self.fake_aws(pull_request=fixture("aws-get-pull-request.json"),
                      differences=fixture("aws-get-differences.json"), blobs=blobs)
        self.fake_vault(resolve=fixture("vault-resolve-nogit.json"))
        self.fake_vloop(fixture("vloop-judge-standalone-pass.json"))
        pr = self.cli("resolve", CC_URL, "--cwd", self.work, "--json")
        pr_file = self.write(self.root / "pr-in.json", json.dumps(pr))
        res = self.cli("prepare", "--pr-file", pr_file, "--json")
        target = fixture("aws-get-pull-request.json")["pullRequest"]["pullRequestTargets"][0]

        calls = [c for c in self.calls("aws") if "get-differences" in c]
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        for flag in NO_PAGING:
            self.assertNotIn(flag, argv)
        self.assertEqual(argv[argv.index("--before-commit-specifier") + 1], target["mergeBase"])
        self.assertEqual(argv[argv.index("--after-commit-specifier") + 1], target["sourceCommit"])
        self.assertEqual(argv[argv.index("--repository-name") + 1], "payments-service")
        self.assertEqual(argv[argv.index("--region") + 1], "eu-west-1")

        patch = Path(res["patch"]).read_text(encoding="utf-8")
        self.assertEqual(res["mode"], "visual")
        self.assertEqual(res["files"], 4)
        self.assertIn("rename from src/old-queue.ts\nrename to src/queue.ts", patch)
        self.assertIn("similarity index 100%", patch)
        self.assertIn("new file mode 100644", patch)
        self.assertIn("deleted file mode 100644", patch)
        self.assertIn("-  b = 2;\n+  b = 3;", patch)
        self.assertNotIn("--- a/src/old-queue.ts", patch)
        self.assertTrue((Path(res["workdir"]) / "head" / "src" / "retry.ts").is_file())


class LocalPrepareVaultContractTest(ContractCase):
    def setUp(self):
        super().setUp()
        self.origin = self.work / "origin.git"
        seed = self.make_repo("seed", files={"app.py": "a\nb\nc\n"})
        self.git(self.work, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(seed, "remote", "add", "origin", str(self.origin))
        self.git(seed, "push", "-q", "origin", "main")
        self.base = self.git(seed, "rev-parse", "HEAD").strip()
        self.git(seed, "checkout", "-q", "-b", "feature")
        self.head = self.commit_files(seed, {"app.py": "a\nB\nc\n"}, "change")
        self.git(seed, "push", "-q", "origin", "feature:refs/pull/7/head")
        parent = self.work / "projects" / "team"
        parent.mkdir(parents=True)
        self.git(parent, "clone", "-q", "--no-local", str(self.origin), "clone")
        self.clone = Path(os.path.realpath(parent / "clone"))

    def local_pr(self, vault):
        return self.pr(base_sha=self.base, head_sha=self.head, merge_base=None, clone=str(self.clone),
                       clones=[{"path": str(self.clone), "remote": "origin", "remote_url": str(self.origin)}],
                       tools={"vloop": None, "vault": str(vault)})

    def test_empty_vault_output_is_stored_as_empty_object_and_empty_list(self):
        vault = self.make_tool("vault", VAULT_SCRIPT)
        pr_file = self.write(self.root / "pr-in.json", json.dumps(self.local_pr(vault)))
        res = self.cli("prepare", "--pr-file", pr_file, "--json")
        workdir = Path(res["workdir"])
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text(encoding="utf-8")), {})
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text(encoding="utf-8")), [])
        self.assertNotIn("warnings", res)
        self.cli("cleanup", "--workdir", workdir, "--json")

    def test_vault_fixtures_are_stored_as_the_producer_printed_them(self):
        vault = self.make_tool("vault", VAULT_SCRIPT)
        self.set_canned("vault", "guardrails", json.dumps(fixture("vault-guardrails.json")))
        self.set_canned("vault", "covering", json.dumps(fixture("vault-covering.json")))
        pr_file = self.write(self.root / "pr-in.json", json.dumps(self.local_pr(vault)))
        res = self.cli("prepare", "--pr-file", pr_file, "--json")
        workdir = Path(res["workdir"])
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text(encoding="utf-8")),
                         fixture("vault-guardrails.json"))
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text(encoding="utf-8")),
                         fixture("vault-covering.json"))
        guardrails = next(c for c in self.calls("vault") if c[:1] == ["guardrails"])
        covering = next(c for c in self.calls("vault") if c[:1] == ["covering"])
        self.assertEqual(guardrails[guardrails.index("--format") + 1], "json")
        self.assertEqual(guardrails[guardrails.index("--paths") + 1:], ["app.py"])
        self.assertEqual(covering[covering.index("--format") + 1], "json")
        self.assertEqual(covering[covering.index("--") + 1:], ["app.py"])
        self.cli("cleanup", "--workdir", workdir, "--json")


@unittest.skipUnless(REVIEWER_SCHEMA.is_file() and JUDGE_SCHEMA.is_file(), "agent-verify-loop checkout not found")
class LiveSchemaContractTest(unittest.TestCase):
    FINDING_FIELDS_READ = {
        "id", "severity", "confidence", "category", "title", "problem", "file", "line", "end_line", "scenario",
        "suggestion", "criterion", "convention_ref", "guardrail_ref",
    }

    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(REVIEWER_SCHEMA.read_text(encoding="utf-8"))
        cls.finding = cls.schema["properties"]["findings"]["items"]
        cls.judge = json.loads(JUDGE_SCHEMA.read_text(encoding="utf-8"))

    def test_reviewer_fixture_matches_the_real_schema(self):
        self.assertEqual(schema_errors(self.schema, fixture("reviewer-verdict-schema2.json")), [])

    def test_the_schema_check_rejects_a_bad_fixture(self):
        bad = fixture("reviewer-verdict-schema2.json")
        bad["findings"][0]["id"] = "X1"
        bad["findings"][0]["severity"] = "critical"
        del bad["summary"]
        self.assertEqual(len(schema_errors(self.schema, bad)), 3)

    def test_fields_record_and_render_read_exist_in_the_schema_finding(self):
        props = set(self.finding["properties"])
        self.assertLessEqual(self.FINDING_FIELDS_READ, props)
        self.assertNotIn("fix", props)

    def test_required_finding_fields_are_the_ones_record_demands(self):
        self.assertEqual(set(self.finding["required"]), {"id", *verdict.FINDING_REQUIRED})
        self.assertLessEqual(set(verdict.REQUIRED), set(self.schema["required"]))

    def test_role_enum_covers_what_record_accepts_for_reviewer(self):
        self.assertIn("reviewer", self.schema["properties"]["role"]["enum"])
        self.assertEqual(self.schema["properties"]["schema"]["enum"], [2])
        self.assertTrue(re.match(self.finding["properties"]["id"]["pattern"], "R1"))

    def test_judge_fixtures_match_the_real_judge_schema(self):
        for name in ("vloop-judge-standalone-fail.json", "vloop-judge-standalone-pass.json"):
            with self.subTest(name):
                self.assertEqual(schema_errors(self.judge, fixture(name)), [])

    def test_fields_render_reads_from_a_judge_exist_in_the_judge_schema(self):
        role_props = set(self.judge["properties"]["roles"]["properties"]["reviewer"]["properties"])
        self.assertLessEqual({"state", "blocking", "minor", "reasons"}, role_props)
        top = set(self.judge["properties"])
        self.assertLessEqual({"result", "roles", "findings", "suggestions"}, top)
        self.assertTrue(self.judge["properties"]["result"]["enum"] == ["pass", "fail", "inconclusive"])

    @unittest.skipUnless((AVL_LIB / "vlooplib" / "verdict.py").is_file(), "vlooplib not found")
    def test_judge_fixture_key_sets_match_the_producer_functions(self):
        code = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from vlooplib import verdict as V\n"
            "print(json.dumps({'finding': sorted(V._finding_record('reviewer', {'id': 'R1'}, {})),\n"
            "                  'role': sorted(V._role_base('pass', None, None))}))\n"
        )
        proc = subprocess.run([sys.executable, "-I", "-c", code, str(AVL_LIB)], capture_output=True, text=True,
                              timeout=60, env=REAL_ENV)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        keys = json.loads(proc.stdout)
        judge = fixture("vloop-judge-standalone-fail.json")
        reviewer_findings = [f for f in judge["findings"] if f["role"] == "reviewer"]
        self.assertTrue(reviewer_findings)
        for finding in reviewer_findings:
            self.assertEqual(sorted(finding), keys["finding"])
        self.assertLessEqual(set(keys["role"]), set(judge["roles"]["reviewer"]))


@unittest.skipUnless(LIVE_VAULT, "agent-vault CLI not found")
class LiveVaultContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="apr-contract-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def vault(self, *args):
        return subprocess.run([LIVE_VAULT, *map(str, args)], capture_output=True, text=True, timeout=60,
                              cwd=str(self.tmp), env=REAL_ENV)

    def test_version_reports_agent_vault_with_contract_2_supported(self):
        data = json.loads(self.vault("version", "--json").stdout)
        self.assertEqual(data["name"], "agent-vault")
        self.assertIn(2, data.get("contracts") or [data.get("contract")])

    def test_resolve_in_a_non_git_dir_has_the_fixture_key_set(self):
        proc = self.vault("resolve", "--cwd", self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        live = json.loads(proc.stdout)
        recorded = fixture("vault-resolve-nogit.json")
        self.assertEqual(set(live) - {"vloop"}, set(recorded) - {"vloop"})
        self.assertIs(live["initialized"], False)
        self.assertIsNone(live["slug"])
        self.assertIsNone(live["vault_dir"])

    def test_guardrails_and_covering_print_nothing_and_exit_0_without_a_vault(self):
        guardrails = self.vault("guardrails", "--cwd", self.tmp, "--format", "json", "--budget", "6000",
                                "--paths", "a.py", "b.py")
        covering = self.vault("covering", "--cwd", self.tmp, "--format", "json", "--", "a.py", "b.py")
        for proc in (guardrails, covering):
            self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)

    def test_prepare_writes_empty_vault_files_from_the_real_cli(self):
        workdir = self.tmp / "wd"
        workdir.mkdir()
        wt = self.tmp / "not-a-repo"
        wt.mkdir()
        with mock.patch.dict(os.environ, REAL_ENV, clear=True):
            warnings = prepare.write_vault_files(workdir, {"tools": {"vault": LIVE_VAULT}}, wt, ["a.py", "b.py"])
        self.assertEqual(warnings, [])
        self.assertEqual(json.loads((workdir / "vault" / "guardrails.json").read_text(encoding="utf-8")), {})
        self.assertEqual(json.loads((workdir / "vault" / "covering.json").read_text(encoding="utf-8")), [])

    def test_discovery_probe_accepts_the_real_cli(self):
        with mock.patch.dict(os.environ, REAL_ENV, clear=True):
            self.assertTrue(discover._vault_ok(discover.probe(LIVE_VAULT)))


@unittest.skipUnless(LIVE_VLOOP, "vloop CLI not found")
class LiveVloopContractTest(unittest.TestCase):
    def test_version_json_has_contract_1(self):
        proc = subprocess.run([LIVE_VLOOP, "version", "--json"], capture_output=True, text=True, timeout=60,
                              env=REAL_ENV)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["contract"], 1)
        self.assertIn(data["name"], discover.VLOOP_NAMES)

    def test_discovery_probe_accepts_the_real_cli(self):
        with mock.patch.dict(os.environ, REAL_ENV, clear=True):
            self.assertTrue(discover._vloop_ok(discover.probe(LIVE_VLOOP)))


if __name__ == "__main__":
    unittest.main()
