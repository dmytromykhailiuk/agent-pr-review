import json
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from . import remote_diff
from .errors import CommandError, PrReviewError
from .util import atomic_write, read_json, run, run_git, write_json, DIFF_FLAGS

WORKDIR_PARENT = "agent-pr-review"
VAULT_TIMEOUT_S = 120
GUARDRAILS_BUDGET = "6000"
D30_HINT = (
    "If an agent-worktree task is active on this repository, git fetch in its main checkout is denied: "
    "run the review outside the task or after /finish-task."
)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _tmp_root():
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    return Path(os.path.realpath(base)) / WORKDIR_PARENT


def _slug(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "pr")).strip("._") or "pr"


def make_workdir(pr):
    root = _tmp_root()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    stem = f"{_slug(pr.get('repo'))}-{_slug(pr.get('id'))}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    for n in range(1, 1000):
        path = root / (stem if n == 1 else f"{stem}-{n}")
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            continue
        os.chmod(path, 0o700)
        return path
    raise PrReviewError("workdir_missing", f"could not create a workdir under {root}")


def _load_pr(path):
    try:
        pr = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PrReviewError("workdir_missing", f"cannot read the PR file {path}: {e}") from None
    if not isinstance(pr, dict) or pr.get("mode") not in ("local", "visual") or not pr.get("head_sha"):
        raise PrReviewError("workdir_missing", f"{path} is not a PR JSON written by `resolve`")
    return pr


def _remote_for(pr):
    clone = pr.get("clone")
    for entry in pr.get("clones") or []:
        if entry.get("path") == clone and entry.get("remote"):
            return entry["remote"]
    return "origin"


def _has_commit(clone, sha):
    if not sha or not _SHA_RE.match(sha):
        return False
    try:
        run_git(clone, ["cat-file", "-e", f"{sha}^{{commit}}"])
    except CommandError:
        return False
    return True


def _fetch(pr, clone):
    remote = _remote_for(pr)
    refs = [r for r in (pr.get("head_fetch_ref"), pr.get("base_fetch_ref")) if r]
    try:
        run_git(clone, ["fetch", "--no-tags", "--no-recurse-submodules", remote, *refs])
    except CommandError as e:
        detail = (e.stderr or e.stdout or str(e)).strip()
        raise PrReviewError("fetch_failed", f"git fetch {remote} {' '.join(refs)} in {clone} failed: {detail}. {D30_HINT}") from None


def _merge_base(pr, clone):
    if pr.get("merge_base"):
        if not _has_commit(clone, pr["merge_base"]):
            raise PrReviewError("sha_missing", f"merge base {pr['merge_base']} is not in {clone} after the fetch")
        return pr["merge_base"]
    base = pr.get("base_sha")
    if not _has_commit(clone, base):
        raise PrReviewError("sha_missing", f"base commit {base} is not in {clone} after the fetch")
    try:
        return run_git(clone, ["merge-base", base, pr["head_sha"]]).strip()
    except CommandError as e:
        raise PrReviewError("sha_missing", f"no merge base of {base} and {pr['head_sha']}: {e.stderr.strip()}") from None


def _changed_paths(wt, merge_base, head_sha):
    out = run_git(wt, ["diff", *DIFF_FLAGS, "--no-renames", "--name-only", "-z", merge_base, head_sha])
    return [p for p in out.split("\0") if p]


def write_brief(workdir, pr):
    description = (pr.get("description") or "").strip() or "(no description)"
    text = (
        "## Context\n\n"
        f"Pull request: {pr.get('title') or ''}\n"
        f"Link: {pr.get('url') or ''}\n"
        f"Author: {pr.get('author') or ''}\n"
        f"Branches: {pr.get('head_ref') or ''} -> {pr.get('base_ref') or ''}\n\n"
        f"{description}\n\n"
        "## Out of scope\n\n"
        "Anything not in this pull request.\n"
    )
    path = Path(workdir) / "brief.md"
    atomic_write(path, text)
    return path


def _vault_json(vault, args, default, warnings):
    try:
        out = run([vault, *args], timeout=VAULT_TIMEOUT_S)
    except CommandError as e:
        warnings.append(f"vault {args[0]} failed: {(e.stderr or e.stdout or str(e)).strip()}")
        return default
    if not out.strip():
        return default
    try:
        return json.loads(out)
    except ValueError:
        warnings.append(f"vault {args[0]} printed invalid JSON")
        return default


def write_vault_files(workdir, pr, wt, paths):
    vault_dir = Path(workdir) / "vault"
    vault = (pr.get("tools") or {}).get("vault")
    warnings = []
    guardrails, covering = {}, []
    if paths and vault:
        guardrails = _vault_json(
            vault, ["guardrails", "--cwd", str(wt), "--format", "json", "--budget", GUARDRAILS_BUDGET, "--paths", *paths],
            {}, warnings)
        covering = _vault_json(vault, ["covering", "--cwd", str(wt), "--format", "json", "--", *paths], [], warnings)
    write_json(vault_dir / "guardrails.json", guardrails)
    write_json(vault_dir / "covering.json", covering)
    return warnings


def _prepare_local(pr, workdir):
    clone = pr.get("clone")
    if not clone or not Path(clone).is_dir():
        raise PrReviewError("fetch_failed", f"local mode needs one clone of the repository, got {clone!r}")
    head = pr["head_sha"]
    _fetch(pr, clone)
    if not _has_commit(clone, head):
        raise PrReviewError("sha_missing", f"head commit {head} is not in {clone} after the fetch")
    merge_base = _merge_base(pr, clone)
    pr["merge_base"] = merge_base
    write_json(workdir / "pr.json", pr)
    wt = workdir / "wt"
    try:
        run_git(clone, ["-c", "core.hooksPath=/dev/null", "worktree", "add", "--detach", str(wt), head])
    except CommandError as e:
        raise PrReviewError("fetch_failed", f"git worktree add {wt} {head} failed: {e.stderr.strip()}") from None
    patch = run_git(wt, ["diff", *DIFF_FLAGS, merge_base, head])
    atomic_write(workdir / "diff.patch", patch)
    brief = write_brief(workdir, pr)
    warnings = write_vault_files(workdir, pr, wt, _changed_paths(wt, merge_base, head))
    files, additions, deletions = remote_diff.patch_stats(patch)
    result = {
        "workdir": str(workdir), "mode": "local", "worktree": str(wt), "patch": str(workdir / "diff.patch"),
        "files": files, "additions": additions, "deletions": deletions,
        "vloop_target": f"{merge_base}..{head}", "brief_file": str(brief),
    }
    if warnings:
        result["warnings"] = warnings
    return result


def _prepare_visual(pr, workdir):
    built = remote_diff.build(pr, workdir)
    if built.get("merge_base") and not pr.get("merge_base"):
        pr["merge_base"] = built["merge_base"]
        write_json(workdir / "pr.json", pr)
    patch = built["patch"]
    atomic_write(workdir / "diff.patch", patch)
    write_json(workdir / "too_large.json", built["too_large"])
    files, additions, deletions = remote_diff.patch_stats(patch)
    result = {
        "workdir": str(workdir), "mode": "visual", "patch": str(workdir / "diff.patch"),
        "files": files, "additions": additions, "deletions": deletions,
        "head_dir": str(workdir / "head"), "head_files": len(built["head_files"]), "too_large": built["too_large"],
    }
    if built.get("unsafe_paths"):
        result["unsafe_paths"] = built["unsafe_paths"]
    return result


def cmd_prepare(args):
    pr = _load_pr(args.pr_file)
    workdir = make_workdir(pr)
    try:
        write_json(workdir / "pr.json", pr)
        if pr["mode"] == "local":
            return _prepare_local(pr, workdir)
        return _prepare_visual(pr, workdir)
    except BaseException:
        remove_workdir(workdir, pr)
        raise


def _registered_worktrees(clone):
    try:
        out = run_git(clone, ["worktree", "list", "--porcelain"])
    except CommandError:
        return set()
    return {os.path.realpath(line[len("worktree "):]) for line in out.splitlines() if line.startswith("worktree ")}


def remove_workdir(workdir, pr=None):
    workdir = Path(workdir)
    if pr is None:
        pr = read_json(workdir / "pr.json", default={})
    wt = workdir / "wt"
    wt_real = os.path.realpath(wt)
    removed_worktree = False
    clone = pr.get("clone") if isinstance(pr, dict) else None
    if clone and Path(clone).is_dir() and pr.get("mode") == "local":
        before = wt_real in _registered_worktrees(clone) or wt.exists()
        try:
            run_git(clone, ["worktree", "remove", "--force", str(wt)])
        except CommandError:
            pass
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        try:
            run_git(clone, ["worktree", "prune"])
        except CommandError:
            pass
        removed_worktree = before and wt_real not in _registered_worktrees(clone) and not wt.exists()
    removed_workdir = False
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
        removed_workdir = not workdir.exists()
    return {"removed_worktree": removed_worktree, "removed_workdir": removed_workdir}


def cmd_cleanup(args):
    workdir = Path(os.path.realpath(os.path.abspath(args.workdir)))
    if workdir.parent.name != WORKDIR_PARENT:
        raise PrReviewError("workdir_missing", f"{args.workdir} is not an agent-pr-review workdir")
    if not workdir.exists():
        return {"removed_worktree": False, "removed_workdir": False}
    return remove_workdir(workdir)
