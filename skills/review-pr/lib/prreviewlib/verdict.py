import json
import re

from .errors import PrReviewError

SCHEMA = 2
ROLES = ("reviewer", "vault")
VERDICTS = ("pass", "fail", "inconclusive")
SEVERITIES = ("blocker", "major", "minor")
CONFIDENCES = ("high", "medium", "low")
FINDING_PREFIX = {"reviewer": "R", "vault": "V"}
SUGGESTION_PREFIX = {"reviewer": "S", "vault": "VS"}
REQUIRED = ("role", "verdict", "summary", "findings")
FINDING_REQUIRED = ("severity", "confidence", "category", "title", "problem")
FINDING_DEFAULTS = {"file": "", "line": None, "suggestion": "", "guardrail_ref": ""}
STRING_FIELDS = ("file", "suggestion", "guardrail_ref", "scenario", "convention_ref", "criterion")

_FENCE = re.compile(r"^[ \t]*```[ \t]*json[ \t]*\r?\n(.*?)\r?\n[ \t]*```[ \t]*$", re.IGNORECASE | re.MULTILINE | re.DOTALL)


def _bad(message):
    return PrReviewError("bad_verdict", message)


def extract_json(text):
    if not isinstance(text, str) or not text.strip():
        raise _bad("the input is empty: expected a final message with a ```json block, or raw verdict JSON")
    fences = list(_FENCE.finditer(text))
    if fences:
        raw = fences[-1].group(1)
        where = "the last ```json block"
    else:
        raw = text.strip()
        where = "the input"
    try:
        data = json.loads(raw)
    except ValueError as e:
        if not fences:
            raise _bad("no ```json block found and the input is not raw JSON") from None
        raise _bad(f"{where} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise _bad(f"{where} is not a JSON object")
    return data


def _text(obj, key, path, required=True):
    value = obj.get(key)
    if value is None and not required:
        return
    if not isinstance(value, str) or (required and not value.strip()):
        raise _bad(f"{path}{key} must be a non-empty string")


def _enum(obj, key, allowed, path):
    value = obj.get(key)
    if isinstance(value, str):
        value = value.strip().lower()
    if value not in allowed:
        raise _bad(f"{path}{key} must be one of {', '.join(allowed)} (got {obj.get(key)!r})")
    obj[key] = value


def _line(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str):
        m = re.match(r"^\s*L?(\d+)", value)
        if m and int(m.group(1)) >= 1:
            return int(m.group(1))
    return None


def _renumber(items, prefix):
    pattern = re.compile(rf"^{re.escape(prefix)}[0-9]+$")
    used = set()
    bad = []
    for i, item in enumerate(items):
        raw = item.get("id")
        cand = raw.strip().upper() if isinstance(raw, str) else None
        if cand and pattern.match(cand) and cand not in used:
            item["id"] = cand
            used.add(cand)
        else:
            bad.append(i)
    n = 0
    for i in bad:
        n += 1
        while f"{prefix}{n}" in used:
            n += 1
        items[i]["id"] = f"{prefix}{n}"
        used.add(items[i]["id"])


def _finding(f, i):
    path = f"findings[{i}]."
    if not isinstance(f, dict):
        raise _bad(f"findings[{i}] must be an object")
    for key in FINDING_REQUIRED:
        if key not in f or f[key] is None:
            raise _bad(f"missing field '{path}{key}'")
    if isinstance(f.get("severity"), str) and f["severity"].strip().lower() == "nit":
        f["severity"] = "minor"
    _enum(f, "severity", SEVERITIES, path)
    _enum(f, "confidence", CONFIDENCES, path)
    _text(f, "category", path)
    _text(f, "title", path)
    _text(f, "problem", path)
    if f.get("suggestion") in (None, "") and f.get("fix") not in (None, ""):
        f["suggestion"] = f["fix"]
    f.pop("fix", None)
    for key, default in FINDING_DEFAULTS.items():
        if f.get(key) is None:
            f[key] = default
    for key in STRING_FIELDS:
        if key in f and not isinstance(f[key], str):
            raise _bad(f"{path}{key} must be a string")
    f["line"] = _line(f.get("line"))
    if "end_line" in f:
        f["end_line"] = _line(f.get("end_line"))
    return f


def _suggestions(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise _bad("suggestions must be an array")
    out = []
    for i, s in enumerate(value):
        if isinstance(s, str):
            s = {"id": None, "text": s}
        if not isinstance(s, dict):
            raise _bad(f"suggestions[{i}] must be an object or a string")
        _text(s, "text", f"suggestions[{i}].")
        if "line" in s:
            s["line"] = _line(s.get("line"))
        out.append(s)
    return out


def validate(data, role=None):
    if not isinstance(data, dict):
        raise _bad("the verdict is not a JSON object")
    for key in REQUIRED:
        if key not in data or data[key] is None:
            raise _bad(f"missing field '{key}'")
    schema = data.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise _bad(f"schema must be {SCHEMA} (got {schema!r})")
    data["schema"] = SCHEMA
    _enum(data, "role", ROLES, "")
    if role is not None and data["role"] != role:
        raise _bad(f"role is {data['role']!r} but the verdict is recorded as {role!r}")
    _enum(data, "verdict", VERDICTS, "")
    if not isinstance(data["summary"], str):
        raise _bad("summary must be a string")
    if not isinstance(data["findings"], list):
        raise _bad("findings must be an array")
    data["findings"] = [_finding(f, i) for i, f in enumerate(data["findings"])]
    _renumber(data["findings"], FINDING_PREFIX[data["role"]])
    data["suggestions"] = _suggestions(data.get("suggestions"))
    _renumber(data["suggestions"], SUGGESTION_PREFIX[data["role"]])
    return data


def load_verdict(text, role=None):
    return validate(extract_json(text), role)
