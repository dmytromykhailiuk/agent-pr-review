import re
import sys
from pathlib import Path, PurePosixPath

from .errors import PrReviewError
from .util import atomic_write, read_json, write_json
from .verdict import load_verdict

PROMPTS = Path(__file__).resolve().parents[2] / "prompts"
AGENTS = {
    "vault": "agent-pr-review:pr-vault-check",
    "visual-reviewer": "agent-verify-loop:verify-reviewer",
}
TEMPLATES = {"vault": "vault-check.md", "visual-reviewer": "visual-reviewer.md"}
MAX_DESCRIPTION = 20000
MAX_LISTED_FILES = 300

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
_BINARY = re.compile(r"^Binary files (?:a/(.+?)|/dev/null) and (?:b/(.+)|/dev/null) differ$")


def _workdir(raw):
    workdir = Path(raw).expanduser().resolve()
    if not workdir.is_dir():
        raise PrReviewError("workdir_missing", f"workdir not found: {workdir}")
    return workdir


def _require(path, what):
    if not path.is_file():
        raise PrReviewError("workdir_missing", f"{what} not found: {path} (run `prepare` first)")
    return path


def render_template(text, values):
    def sub(m):
        key = m.group(1)
        if key not in values:
            raise KeyError(f"template placeholder {{{{{key}}}}} has no value")
        return str(values[key])

    return _PLACEHOLDER.sub(sub, text)


def _unquote(path):
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        inner = path[1:-1]
        return re.sub(r'\\(["\\tn])', lambda m: {"t": "\t", "n": "\n"}.get(m.group(1), m.group(1)), inner)
    return path


def _side(value, prefix):
    value = _unquote(value.split("\t", 1)[0])
    if value == "/dev/null":
        return None
    return value[len(prefix):] if value.startswith(prefix) else value


def _header_path(line):
    rest = line[len("diff --git "):]
    if rest.startswith("a/") and (len(rest) - 5) % 2 == 0:
        half = (len(rest) - 5) // 2
        a, sep, b = rest[2:2 + half], rest[2 + half:5 + half], rest[5 + half:]
        if sep == " b/" and a == b:
            return a
    return None


def changed_paths(patch):
    paths = []
    current = None

    def flush():
        if current is None:
            return
        path = current["new"] or current["rename"] or current["old"] or current["header"]
        if path and path not in paths:
            paths.append(path)

    for line in patch.splitlines():
        if line.startswith("diff --git "):
            flush()
            current = {"header": _header_path(line), "new": None, "old": None, "rename": None}
            continue
        if current is None:
            continue
        if line.startswith("+++ "):
            current["new"] = _side(line[4:], "b/")
        elif line.startswith("--- "):
            current["old"] = _side(line[4:], "a/")
        elif line.startswith("rename to "):
            current["rename"] = _unquote(line[len("rename to "):])
        else:
            m = _BINARY.match(line)
            if m:
                current["new"] = m.group(2)
                current["old"] = m.group(1)
    flush()
    return paths


def _safe_rel(path):
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        return None
    return p


def _file_list(paths, head_dir=None):
    if not paths:
        return "- (the patch lists no files)"
    lines = []
    for path in paths[:MAX_LISTED_FILES]:
        line = f"- `{path}`"
        if head_dir is not None:
            rel = _safe_rel(path)
            if rel is not None and (head_dir / rel).is_file():
                line += f" (head copy: `{head_dir / rel}`)"
            else:
                line += " (no head copy: review it from the patch)"
        lines.append(line)
    if len(paths) > MAX_LISTED_FILES:
        lines.append(f"- … and {len(paths) - MAX_LISTED_FILES} more (see the patch)")
    return "\n".join(lines)


def _description(pr):
    text = (pr.get("description") or "").strip()
    if not text:
        return "(no description)"
    if len(text) > MAX_DESCRIPTION:
        text = text[:MAX_DESCRIPTION] + "\n\n[… description truncated]"
    return text


def _or(value, fallback="(unknown)"):
    if value is None or value == "":
        return fallback
    return value


def _values(pr, workdir, paths):
    vault = pr.get("vault") or {}
    return {
        "url": _or(pr.get("url")),
        "host": _or(pr.get("host")),
        "repo": _or(pr.get("repo")),
        "id": _or(pr.get("id")),
        "title": _or(pr.get("title"), "(no title)"),
        "author": _or(pr.get("author")),
        "base_ref": _or(pr.get("base_ref")),
        "head_ref": _or(pr.get("head_ref")),
        "base_sha": _or(pr.get("base_sha")),
        "head_sha": _or(pr.get("head_sha")),
        "merge_base": _or(pr.get("merge_base")),
        "description": _description(pr),
        "mode": _or(pr.get("mode")),
        "reason": _or(pr.get("reason")),
        "vault_dir": _or(vault.get("vault_dir")),
        "vault_slug": _or(vault.get("slug")),
        "workdir": str(workdir),
        "pr_file": str(workdir / "pr.json"),
        "patch_path": str(workdir / "diff.patch"),
        "worktree": str(workdir / "wt"),
        "head_dir": str(workdir / "head"),
        "guardrails_path": str(workdir / "vault" / "guardrails.json"),
        "covering_path": str(workdir / "vault" / "covering.json"),
        "file_count": len(paths),
    }


def cmd_task(args):
    role = args.role
    workdir = _workdir(args.workdir)
    pr = read_json(_require(workdir / "pr.json", "pr.json"), default=None)
    if not isinstance(pr, dict):
        raise PrReviewError("workdir_missing", f"pr.json is not valid JSON: {workdir / 'pr.json'}")
    patch_path = _require(workdir / "diff.patch", "diff.patch")
    if role == "vault":
        if pr.get("mode") != "local":
            raise PrReviewError(
                "workdir_missing",
                f"the vault check runs only in local mode; this workdir is in {pr.get('mode')!r} mode "
                f"(reason: {pr.get('reason')!r}), so it has no vault inputs",
            )
        _require(workdir / "vault" / "guardrails.json", "vault/guardrails.json")
        _require(workdir / "vault" / "covering.json", "vault/covering.json")
    paths = changed_paths(patch_path.read_text(encoding="utf-8", errors="replace"))
    values = _values(pr, workdir, paths)
    values["files"] = _file_list(paths, workdir / "head" if role == "visual-reviewer" else None)
    template = (PROMPTS / TEMPLATES[role]).read_text(encoding="utf-8")
    task_file = workdir / "tasks" / f"{role}.md"
    atomic_write(task_file, render_template(template, values))
    return {"role": role, "agent": AGENTS[role], "task_file": str(task_file)}


def _read_input(args):
    if args.file is None:
        return sys.stdin.read()
    try:
        return Path(args.file).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise PrReviewError("bad_verdict", f"cannot read {args.file}: {e}") from None


def cmd_record(args):
    workdir = _workdir(args.workdir)
    data = load_verdict(_read_input(args), role=args.role)
    write_json(workdir / "verdicts" / f"{args.role}.json", data)
    return {"role": args.role, "verdict": data["verdict"], "findings": len(data["findings"])}
