import os
import re
import sys
import time

from . import prlink
from .util import out_dir

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+-pr-[0-9]+-[0-9a-f]{7}\.html$")
GENERATOR_TAG = b'<meta name="generator" content="agent-pr-review">'
HEAD_BYTES = 4096
KEEP_DAYS_ENV = "AGENT_PR_REVIEW_KEEP_DAYS"
DEFAULT_KEEP_DAYS = 14
DAY_S = 86400


def _fail(message):
    sys.stderr.write(message + "\n")
    raise SystemExit(2)


def _is_generated(entry):
    if not NAME_RE.match(entry.name):
        return False
    try:
        if not entry.is_file(follow_symlinks=False):
            return False
        with open(entry.path, "rb") as f:
            return GENERATOR_TAG in f.read(HEAD_BYTES)
    except OSError:
        return False


def _keep_days():
    raw = os.environ.get(KEEP_DAYS_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_KEEP_DAYS
    try:
        days = int(raw.strip())
    except ValueError:
        _fail(f"{KEEP_DAYS_ENV} must be a non-negative integer, got {raw!r}")
    if days < 0:
        _fail(f"{KEEP_DAYS_ENV} must be a non-negative integer, got {raw!r}")
    return days


def _result(directory, removed, kept, dry_run):
    return {"out_dir": str(directory), "removed": removed, "kept": kept, "dry_run": dry_run}


def cmd_prune(args):
    directory = out_dir(getattr(args, "out", None))
    dry_run = bool(getattr(args, "dry_run", False))
    older = getattr(args, "older_than_days", None)
    pr_url = getattr(args, "pr_url", None)

    pr_re = None
    if pr_url:
        pr = prlink.parse(pr_url)
        pr_re = re.compile(rf"^{re.escape(pr['repo'])}-pr-{pr['id']}-[0-9a-f]{{7}}\.html$")
    elif getattr(args, "auto", False):
        older = _keep_days()
        if older == 0:
            return _result(directory, [], 0, dry_run)
    elif older is not None:
        if older < 0:
            _fail("--older-than-days must be >= 0")
    elif not getattr(args, "all", False):
        _fail("exactly one of --auto, --all, --older-than-days, --pr-url is required")

    keep = getattr(args, "keep", None)
    keep_path = os.path.abspath(os.path.expanduser(keep)) if keep else None

    try:
        entries = sorted(os.scandir(directory), key=lambda e: e.name)
    except OSError:
        return _result(directory, [], 0, dry_run)

    cutoff = time.time() - older * DAY_S if older is not None else None
    removed = []
    kept = 0
    for entry in entries:
        if not _is_generated(entry):
            continue
        path = os.path.join(str(directory), entry.name)
        selected = True
        if pr_re is not None:
            selected = bool(pr_re.match(entry.name))
        elif cutoff is not None:
            try:
                selected = entry.stat(follow_symlinks=False).st_mtime < cutoff
            except OSError:
                continue
        if not selected or (keep_path and os.path.abspath(path) == keep_path):
            kept += 1
            continue
        if dry_run:
            removed.append(path)
            continue
        try:
            os.unlink(path)
        except FileNotFoundError:
            continue
        except OSError:
            kept += 1
            continue
        removed.append(path)
    return _result(directory, removed, kept, dry_run)
