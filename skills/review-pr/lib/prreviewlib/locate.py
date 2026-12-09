import os
import re
from urllib.parse import urlparse

from .errors import CommandError
from .util import run_git

MAX_DEPTH = 4
ROOTS_ENV = "AGENT_PR_REVIEW_ROOTS"
SKIP_DIRS = frozenset({
    "node_modules", ".git", ".worktrees", ".agent-session", "dist", "build", ".venv", "venv",
})

_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
_CODECOMMIT_HOST = re.compile(r"^git-codecommit(?:-fips)?\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$")
_CODECOMMIT_PATH = re.compile(r"^v1/repos/([^/]+)$")
_CODECOMMIT_SHORT = re.compile(
    r"^codecommit(?:::([a-z0-9-]+))?://(?:[^@/]+@)?([^/@]+)/?$", re.IGNORECASE
)
_SCP_LIKE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)$")
_REMOTE_LINE = re.compile(r"^(\S+)\t(.+) \((fetch|push)\)$")


def normalize_remote(url):
    url = (url or "").strip()
    if not url:
        return None
    short = _CODECOMMIT_SHORT.match(url)
    if short:
        return {"host": "codecommit", "owner": None, "repo": short.group(2), "region": short.group(1)}
    if "://" in url:
        parsed = urlparse(url)
        host, path = (parsed.hostname or "").lower(), parsed.path
    else:
        scp = _SCP_LIKE.match(url)
        if not scp:
            return None
        host, path = scp.group(1).lower(), scp.group(2)
    path = path.strip("/")
    if host in _GITHUB_HOSTS:
        parts = path.split("/")
        if len(parts) != 2 or not all(parts):
            return None
        owner, repo = parts
        if repo.endswith(".git"):
            repo = repo[:-4]
        if not repo:
            return None
        return {"host": "github", "owner": owner, "repo": repo, "region": None}
    cc_host = _CODECOMMIT_HOST.match(host)
    if cc_host:
        cc_path = _CODECOMMIT_PATH.match(path)
        if not cc_path:
            return None
        return {"host": "codecommit", "owner": None, "repo": cc_path.group(1), "region": cc_host.group(1)}
    return None


def remote_matches(url, pr):
    info = normalize_remote(url)
    if not info or info["host"] != pr.get("host"):
        return False
    if info["host"] == "github":
        return (
            info["owner"].lower() == str(pr.get("owner") or "").lower()
            and info["repo"].lower() == str(pr.get("repo") or "").lower()
        )
    if info["repo"] != pr.get("repo"):
        return False
    if info["region"] and pr.get("region") and info["region"] != pr.get("region"):
        return False
    return True


def roots_from_env(env=None):
    raw = (env if env is not None else os.environ).get(ROOTS_ENV, "")
    return [os.path.expanduser(p) for p in raw.split(os.pathsep) if p.strip()]


def _git(path, args):
    try:
        return run_git(path, args)
    except CommandError:
        return None


def _toplevel(path):
    out = _git(path, ["rev-parse", "--show-toplevel"])
    if not out or not out.strip():
        return None
    return os.path.realpath(out.strip())


def _common_dir(path):
    out = _git(path, ["rev-parse", "--git-common-dir"])
    if not out or not out.strip():
        return os.path.realpath(path)
    return os.path.realpath(os.path.join(path, out.strip()))


def _remotes(path):
    out = _git(path, ["remote", "-v"])
    fetch, push = {}, {}
    for line in (out or "").splitlines():
        m = _REMOTE_LINE.match(line.rstrip())
        if m:
            (fetch if m.group(3) == "fetch" else push).setdefault(m.group(1), m.group(2))
    merged = dict(fetch)
    for name, url in push.items():
        merged.setdefault(name, url)
    return list(merged.items())


def _match_repo(path, pr):
    matching = [(name, url) for name, url in _remotes(path) if remote_matches(url, pr)]
    if not matching:
        return None
    matching.sort(key=lambda item: item[0] != "origin")
    name, url = matching[0]
    return {"path": os.path.realpath(path), "remote": name, "remote_url": url}


def clone_at(path, pr):
    top = _toplevel(path)
    return _match_repo(top, pr) if top else None


def _walk_repos(root, max_depth=MAX_DEPTH):
    stack = [(os.path.realpath(root), 0)]
    while stack:
        directory, depth = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            continue
        if any(e.name == ".git" for e in entries):
            yield directory
            continue
        if depth >= max_depth:
            continue
        children = []
        for e in entries:
            try:
                if e.name not in SKIP_DIRS and e.is_dir(follow_symlinks=False):
                    children.append((e.path, depth + 1))
            except OSError:
                continue
        stack.extend(reversed(children))


def find_clones(pr, cwd, roots=()):
    found, seen = [], set()

    def consider(path):
        clone = _match_repo(path, pr)
        if not clone:
            return
        key = _common_dir(path)
        if key in seen:
            return
        seen.add(key)
        found.append(clone)

    inside_repo = False
    if cwd:
        top = _toplevel(cwd)
        if top:
            inside_repo = True
            consider(top)
        if not inside_repo:
            for repo in _walk_repos(cwd):
                consider(repo)
    for root in roots:
        for repo in _walk_repos(root):
            consider(repo)
    return found
