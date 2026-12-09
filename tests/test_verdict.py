import copy
import json
import unittest

import _base

from prreviewlib.errors import PrReviewError
from prreviewlib.verdict import extract_json, load_verdict

FINDING = {
    "id": "R1", "severity": "major", "confidence": "high", "category": "correctness",
    "title": "Off-by-one", "problem": "The loop skips the last item.", "file": "src/a.py", "line": 12,
    "suggestion": "Use range(n).",
}
REVIEWER = {
    "schema": 2, "role": "reviewer", "verdict": "fail", "summary": "One bug.",
    "findings": [FINDING], "suggestions": [{"id": "S1", "text": "Add a test."}],
}
VAULT = {
    "schema": 2, "role": "vault", "verdict": "fail", "summary": "Breaks an ADR.",
    "findings": [{
        "id": "V1", "severity": "blocker", "confidence": "high", "category": "convention", "title": "ADR broken",
        "problem": "ADR says \"no network\"; diff adds fetch().", "file": "x.js", "line": 3,
        "guardrail_ref": "[[architecture/adr/0001-offline]]",
    }],
    "suggestions": [],
}


def raw(obj):
    return json.dumps(obj)


class ExtractTest(unittest.TestCase):
    def test_final_message_takes_last_json_fence(self):
        first = dict(REVIEWER, verdict="pass", findings=[])
        text = (
            "Here is my review.\n\n```json\n" + raw(first) + "\n```\n\nCorrection, final:\n\n"
            "```python\nprint('x')\n```\n\n```json\n" + raw(REVIEWER) + "\n```\n"
        )
        self.assertEqual(extract_json(text)["verdict"], "fail")

    def test_raw_json(self):
        self.assertEqual(extract_json("  " + raw(VAULT) + "\n")["role"], "vault")

    def test_prose_without_json_is_bad_verdict(self):
        with self.assertRaises(PrReviewError) as cm:
            extract_json("I reviewed it and it looks fine.")
        self.assertEqual(cm.exception.code, "bad_verdict")

    def test_empty_input(self):
        with self.assertRaises(PrReviewError) as cm:
            extract_json("  \n")
        self.assertEqual(cm.exception.code, "bad_verdict")

    def test_invalid_json_in_fence(self):
        with self.assertRaises(PrReviewError) as cm:
            extract_json("Summary\n```json\n{\"role\": \n```\n")
        self.assertIn("not valid JSON", cm.exception.message)

    def test_array_is_rejected(self):
        with self.assertRaises(PrReviewError) as cm:
            extract_json("[1, 2]")
        self.assertIn("not a JSON object", cm.exception.message)


class ValidateTest(unittest.TestCase):
    def bad(self, obj, role=None):
        with self.assertRaises(PrReviewError) as cm:
            load_verdict(raw(obj), role=role)
        self.assertEqual(cm.exception.code, "bad_verdict")
        return cm.exception.message

    def test_valid_reviewer_and_vault(self):
        self.assertEqual(load_verdict(raw(REVIEWER), role="reviewer")["findings"][0]["id"], "R1")
        out = load_verdict(raw(VAULT), role="vault")
        self.assertEqual(out["findings"][0]["guardrail_ref"], "[[architecture/adr/0001-offline]]")

    def test_missing_top_level_fields_are_named(self):
        for key in ("role", "verdict", "summary", "findings"):
            obj = copy.deepcopy(REVIEWER)
            del obj[key]
            self.assertIn(f"'{key}'", self.bad(obj))

    def test_missing_finding_fields_are_named(self):
        for key in ("severity", "confidence", "category", "title", "problem"):
            obj = copy.deepcopy(REVIEWER)
            del obj["findings"][0][key]
            self.assertIn(f"findings[0].{key}", self.bad(obj))

    def test_invalid_enums(self):
        self.assertIn("verdict", self.bad(dict(REVIEWER, verdict="ok")))
        obj = copy.deepcopy(REVIEWER)
        obj["findings"][0]["severity"] = "critical"
        self.assertIn("findings[0].severity", self.bad(obj))
        obj = copy.deepcopy(REVIEWER)
        obj["findings"][0]["confidence"] = "sure"
        self.assertIn("findings[0].confidence", self.bad(obj))
        self.assertIn("role", self.bad(dict(REVIEWER, role="qa")))

    def test_wrong_schema(self):
        self.assertIn("schema", self.bad(dict(REVIEWER, schema=1)))

    def test_missing_schema_and_suggestions_default(self):
        obj = copy.deepcopy(REVIEWER)
        del obj["schema"]
        del obj["suggestions"]
        out = load_verdict(raw(obj))
        self.assertEqual(out["schema"], 2)
        self.assertEqual(out["suggestions"], [])

    def test_role_mismatch(self):
        self.assertIn("recorded as 'vault'", self.bad(REVIEWER, role="vault"))

    def test_findings_must_be_list(self):
        self.assertIn("findings", self.bad(dict(REVIEWER, findings={"id": "R1"})))

    def test_fix_alias(self):
        obj = copy.deepcopy(REVIEWER)
        del obj["findings"][0]["suggestion"]
        obj["findings"][0]["fix"] = "Use range(n)."
        f = load_verdict(raw(obj))["findings"][0]
        self.assertEqual(f["suggestion"], "Use range(n).")
        self.assertNotIn("fix", f)

    def test_suggestion_wins_over_fix(self):
        obj = copy.deepcopy(REVIEWER)
        obj["findings"][0]["fix"] = "other"
        self.assertEqual(load_verdict(raw(obj))["findings"][0]["suggestion"], "Use range(n).")

    def test_extra_fields_tolerated(self):
        obj = copy.deepcopy(REVIEWER)
        obj["run_id"] = None
        obj["coverage"] = {"files_reviewed": 3}
        obj["findings"][0]["scenario"] = "n=3"
        obj["findings"][0]["custom"] = {"x": 1}
        out = load_verdict(raw(obj))
        self.assertEqual(out["coverage"], {"files_reviewed": 3})
        self.assertEqual(out["findings"][0]["custom"], {"x": 1})

    def test_normalization(self):
        obj = copy.deepcopy(VAULT)
        obj["verdict"] = " FAIL "
        obj["findings"][0].update(id="R7", severity="nit", line="L42")
        obj["findings"].append(dict(obj["findings"][0], id="v1", line=0))
        obj["suggestions"] = ["Update the feature note.", {"id": "S9", "text": "x", "line": "5"}]
        out = load_verdict(raw(obj), role="vault")
        self.assertEqual(out["verdict"], "fail")
        self.assertEqual([f["id"] for f in out["findings"]], ["V2", "V1"])
        self.assertEqual(out["findings"][0]["severity"], "minor")
        self.assertEqual(out["findings"][0]["line"], 42)
        self.assertIsNone(out["findings"][1]["line"])
        self.assertEqual([s["id"] for s in out["suggestions"]], ["VS1", "VS2"])
        self.assertEqual(out["suggestions"][1]["line"], 5)

    def test_optional_finding_fields_get_defaults(self):
        obj = copy.deepcopy(REVIEWER)
        for key in ("file", "line", "suggestion"):
            del obj["findings"][0][key]
        f = load_verdict(raw(obj))["findings"][0]
        self.assertEqual((f["file"], f["line"], f["suggestion"], f["guardrail_ref"]), ("", None, "", ""))

    def test_empty_title_rejected(self):
        obj = copy.deepcopy(REVIEWER)
        obj["findings"][0]["title"] = " "
        self.assertIn("findings[0].title", self.bad(obj))


if __name__ == "__main__":
    unittest.main()
