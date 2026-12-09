import json
import re
from pathlib import Path

from . import diffparse
from .discover import find_vloop
from .errors import CommandError, PrReviewError
from .util import atomic_write, now_iso, out_dir, read_json, run

ASSETS = Path(__file__).resolve().parent.parent.parent / "assets"
PAYLOAD_CAP = 5 * 1024 * 1024
VLOOP_TIMEOUT_S = 120

PR_KEYS = ("url", "host", "repo", "id", "title", "author", "base_ref", "head_ref", "head_sha", "mode", "reason")
SEVERITIES = ("blocker", "major", "minor")
VERDICTS = ("pass", "fail", "inconclusive")

MARKER_RE = re.compile(r"/\*__DATA__\*/null|/\*__(HLJS_LIGHT|HLJS_DARK|HLJS|VIEWER_CSS|VIEWER_JS)__\*/")
SCRIPT_BREAK_RE = re.compile(r"<(?=/script|!--|script)", re.IGNORECASE)
NAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _text(value):
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _line(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        n = int(value.strip())
        return n if n > 0 else None
    return None


def _file(value):
    path = _text(value).strip()
    while path.startswith("./"):
        path = path[2:]
    return path or None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _workdir(args):
    workdir = Path(args.workdir).expanduser()
    if not (workdir / "pr.json").is_file():
        raise PrReviewError("workdir_missing", f"The review workdir {workdir} does not exist or has no pr.json.")
    return workdir.resolve()


def apply_cap(files, cap=None):
    cap = PAYLOAD_CAP if cap is None else cap
    used = 0
    over = False
    for f in files:
        size = len(json.dumps(f["hunks"], ensure_ascii=False).encode("utf-8"))
        if not over and used + size > cap:
            over = True
        if over:
            if f["hunks"]:
                f["hunks"] = []
                f["omitted"] = True
        else:
            used += size
    return files


def _problem(problem, extra_label, extra):
    problem, extra = _text(problem).strip(), _text(extra).strip()
    if not extra:
        return problem
    return f"{problem}\n\n{extra_label}: {extra}" if problem else f"{extra_label}: {extra}"


def _role_entry(role, verdict, summary, advisory, blocking, minor):
    return {"role": role, "verdict": verdict, "summary": summary, "advisory": advisory,
            "counts": {"blocking": blocking, "minor": minor}}


def _suggestion(role, s, index):
    if isinstance(s, dict):
        return {"role": role, "id": _text(s.get("id")) or f"S{index}", "text": _text(s.get("text")),
                "file": _file(s.get("file")), "line": _line(s.get("line"))}
    return {"role": role, "id": f"S{index}", "text": _text(s), "file": None, "line": None}


def load_vloop(run_id):
    try:
        vloop = find_vloop()
        out = run([vloop, "findings", "--run", run_id, "--json"], timeout=VLOOP_TIMEOUT_S)
    except PrReviewError as e:
        return None, e.message
    except CommandError as e:
        return None, e.stderr.strip() or e.stdout.strip() or str(e)
    try:
        data = json.loads(out)
    except ValueError:
        return None, "vloop findings printed invalid JSON"
    if (not isinstance(data, dict) or not isinstance(data.get("roles"), dict)
            or _text(data.get("result")).lower() not in VERDICTS):
        return None, "vloop findings JSON has an unexpected shape"
    return data, None


def vloop_part(data):
    roles = data["roles"]
    order = [r for r in data.get("roles_order") or [] if r in roles]
    order += [r for r in roles if r not in order]
    entries = []
    for role in order:
        info = roles[role] if isinstance(roles[role], dict) else {}
        state = _text(info.get("state") or "inconclusive").lower()
        notes = [_text(x) for x in (info.get("reasons") or []) + (info.get("notes") or []) if x]
        entries.append(_role_entry(role, state.upper(), "; ".join(notes), bool(info.get("advisory")),
                                   _int(info.get("blocking")), _int(info.get("minor"))))
    findings = []
    for f in data.get("findings") or []:
        if not isinstance(f, dict) or f.get("waived"):
            continue
        severity = _text(f.get("severity")).lower()
        findings.append({
            "role": _text(f.get("role")),
            "id": _text(f.get("id")),
            "severity": severity if severity in SEVERITIES else "minor",
            "blocking": bool(f.get("blocking")),
            "downgraded_from": _text(f.get("downgraded_from")) or None,
            "title": _text(f.get("title")),
            "problem": _problem(f.get("problem"), "Scenario", f.get("scenario")),
            "suggestion": _text(f.get("suggestion")),
            "file": _file(f.get("file")),
            "line": _line(f.get("line")),
        })
    suggestions = [_suggestion(_text(s.get("role")), s, i)
                   for i, s in enumerate(data.get("suggestions") or [], 1) if isinstance(s, dict)]
    return entries, findings, suggestions, _text(data.get("result")).lower()


def plugin_part(role, verdict):
    raw = [f for f in verdict.get("findings") or [] if isinstance(f, dict)]
    findings = []
    for f in raw:
        severity = _text(f.get("severity")).lower()
        severity = severity if severity in SEVERITIES else "minor"
        suggestion = f.get("suggestion") if f.get("suggestion") not in (None, "") else f.get("fix")
        findings.append({
            "role": role,
            "id": _text(f.get("id")),
            "severity": severity,
            "blocking": severity == "blocker",
            "downgraded_from": None,
            "title": _text(f.get("title")),
            "problem": _problem(f.get("problem"), "Rule", f.get("guardrail_ref")),
            "suggestion": _text(suggestion),
            "file": _file(f.get("file")),
            "line": _line(f.get("line")),
        })
    blocking = sum(1 for f in findings if f["blocking"])
    stated = _text(verdict.get("verdict")).lower()
    if blocking:
        state = "fail"
    elif stated in ("pass", "fail"):
        state = "pass"
    else:
        state = "inconclusive"
    summary = _text(verdict.get("summary")).strip()
    if stated == "fail" and state == "pass":
        summary = f"{summary} (no blocker findings)".strip()
    entry = _role_entry(role, state.upper(), summary, False, blocking, len(findings) - blocking)
    suggestions = [_suggestion(role, s, i) for i, s in enumerate(verdict.get("suggestions") or [], 1)]
    return entry, findings, suggestions


def load_plugin_verdicts(workdir):
    out = {}
    vdir = workdir / "verdicts"
    if not vdir.is_dir():
        return out
    for path in sorted(vdir.glob("*.json")):
        data = read_json(path, default=None)
        if not isinstance(data, dict):
            out[path.stem] = None
            continue
        out[_text(data.get("role")) or path.stem] = data
    return out


def build_review(workdir, pr, vloop_run):
    roles, findings, suggestions = [], [], []
    states = []
    vloop_roles = set()
    if vloop_run:
        data, error = load_vloop(vloop_run)
        if data is None:
            roles.append(_role_entry("reviewer", "INCONCLUSIVE", f"vloop findings failed: {error}", False, 0, 0))
            vloop_roles.add("reviewer")
            states.append("inconclusive")
        else:
            entries, vf, vs, result = vloop_part(data)
            roles += entries
            findings += vf
            suggestions += vs
            vloop_roles.update(e["role"] for e in entries)
            states.append(result)

    plugin = load_plugin_verdicts(workdir)
    required = ["vault"] if pr.get("mode") == "local" else []
    if pr.get("mode") != "local" or not vloop_run:
        required.append("reviewer")
    for role in required + [r for r in plugin if r not in required]:
        if role in vloop_roles:
            continue
        verdict = plugin.get(role)
        if verdict is None:
            why = "the verdict file is unreadable" if role in plugin else "no verdict was recorded"
            roles.append(_role_entry(role, "INCONCLUSIVE", why, False, 0, 0))
            states.append("inconclusive")
            continue
        entry, pf, ps = plugin_part(role, verdict)
        roles.append(entry)
        findings += pf
        suggestions += ps
        states.append(entry["verdict"].lower())

    result = "FAIL" if "fail" in states else "INCONCLUSIVE" if "inconclusive" in states or not states else "PASS"
    return result, roles, findings, suggestions


def _pr_payload(pr):
    out = {k: pr.get(k) for k in PR_KEYS}
    out["id"] = _int(pr.get("id"))
    return out


def output_name(pr):
    repo = NAME_UNSAFE_RE.sub("-", _text(pr.get("repo"))).strip("-") or "repo"
    sha = _text(pr.get("head_sha"))
    sha7 = sha[:7].lower() if SHA_RE.match(sha) else "0000000"
    return f"{repo}-pr-{_int(pr.get('id'))}-{sha7}.html"


def json_for_script(payload):
    text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def script_safe(js):
    return SCRIPT_BREAK_RE.sub(r"\\x3C", js)


def style_safe(css):
    return css.replace("</", "<\\/")


def _asset(rel):
    return (ASSETS / rel).read_text(encoding="utf-8")


def build_html(payload):
    parts = {
        "HLJS_LIGHT": style_safe(_asset("vendor/github.min.css")),
        "HLJS_DARK": style_safe(_asset("vendor/github-dark.min.css")),
        "VIEWER_CSS": style_safe(_asset("viewer.css")),
        "HLJS": script_safe(_asset("vendor/highlight.min.js")),
        "VIEWER_JS": script_safe(_asset("viewer.js")),
    }
    data = json_for_script(payload)
    return MARKER_RE.sub(lambda m: data if m.group(1) is None else parts[m.group(1)], _asset("viewer.html"))


def cmd_render(args):
    workdir = _workdir(args)
    pr = read_json(workdir / "pr.json", default=None)
    if not isinstance(pr, dict):
        raise PrReviewError("workdir_missing", f"{workdir / 'pr.json'} is not valid PR JSON.")
    patch_path = workdir / "diff.patch"
    patch = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
    files = diffparse.payload_files(patch)
    listed = read_json(workdir / "too_large.json", default=None)
    unavailable = {_file(p) for p in listed if isinstance(p, str)} if isinstance(listed, list) else set()
    for f in files:
        if f.get("path") in unavailable or f.get("old_path") in unavailable:
            f["too_large"] = True
    files = apply_cap(files)
    result, roles, findings, suggestions = build_review(workdir, pr, args.vloop_run)
    payload = {
        "pr": _pr_payload(pr),
        "generated_at": now_iso(),
        "result": result,
        "roles": roles,
        "findings": findings,
        "suggestions": suggestions,
        "files": files,
    }
    target = out_dir(args.out) / output_name(pr)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, build_html(payload))
    counts = {
        "blocking": sum(r["counts"]["blocking"] for r in roles),
        "minor": sum(r["counts"]["minor"] for r in roles),
        "findings": len(findings),
        "suggestions": len(suggestions),
        "files": len(files),
    }
    return {"html": str(target), "result": result, "counts": counts}
