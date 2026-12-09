import json
import os
import re
from urllib.parse import parse_qs, unquote, urlparse

from . import discover, hosts, locate
from .errors import CommandError, PrReviewError
from .util import run

CONTRACT = 1

GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
_GITHUB_PATH = re.compile(
    r"^/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/pull/(?P<id>[0-9]+)"
    r"(?:/(?:files|commits|checks)(?:/[^/]+)*)?/?$"
)
_CONSOLE_HOST = re.compile(r"^(?:(?P<region>[a-z0-9-]+)\.)?console\.aws\.amazon\.com$")
_CODECOMMIT_PATH = re.compile(
    r"^/codesuite/codecommit/repositories/(?P<repo>[^/]+)/pull-requests/(?P<id>[0-9]+)"
    r"(?:/(?:changes|details|activity|commits))?/?$"
)
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z0-9]+)+$")


def _bad(url, why):
    return PrReviewError("bad_url", f"Not a supported pull request link ({why}): {url}")


def _github(url, parsed):
    m = _GITHUB_PATH.match(parsed.path)
    if not m or int(m.group("id")) < 1:
        raise _bad(url, "expected https://github.com/<owner>/<repo>/pull/<number>")
    return {
        "host": "github",
        "owner": m.group("owner"),
        "repo": m.group("repo"),
        "id": int(m.group("id")),
        "region": None,
    }


def _codecommit(url, parsed, host_region):
    m = _CODECOMMIT_PATH.match(parsed.path)
    repo = unquote(m.group("repo")) if m else ""
    if not m or not _REPO_NAME.match(repo) or int(m.group("id")) < 1:
        raise _bad(url, "expected .../codesuite/codecommit/repositories/<repo>/pull-requests/<id>")
    query = parse_qs(parsed.query).get("region")
    region = (query[0] if query and query[0] else None) or host_region
    if not region or not _REGION.match(region):
        raise _bad(url, "the CodeCommit region is missing: use the region in the host or ?region=")
    return {"host": "codecommit", "owner": None, "repo": repo, "id": int(m.group("id")), "region": region}


def parse(url):
    if not isinstance(url, str) or not url.strip():
        raise PrReviewError("bad_url", "No pull request link was given.")
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise _bad(url, "not an http(s) link")
    host = parsed.hostname.lower()
    if host in GITHUB_HOSTS:
        fields = _github(url, parsed)
    else:
        console = _CONSOLE_HOST.match(host)
        if not console:
            raise PrReviewError(
                "unsupported_host",
                f"Unsupported host {host}: only github.com and AWS CodeCommit console links are supported.",
            )
        fields = _codecommit(url, parsed, console.group("region"))
    return {"url": url, **fields}


def _vault_state(vault_cli, clone):
    state = {"initialized": False, "vault_dir": None, "slug": None}
    try:
        data = json.loads(run([vault_cli, "resolve", "--cwd", clone], timeout=60))
    except (CommandError, ValueError):
        return state
    if not isinstance(data, dict):
        return state
    state["slug"] = data.get("slug") or None
    if data.get("initialized"):
        state["initialized"] = True
        state["vault_dir"] = data.get("vault_dir") or None
    return state


def _select_clone(pr, clones, explicit):
    if explicit:
        path = os.path.realpath(os.path.expanduser(explicit))
        for clone in clones:
            if clone["path"] == path:
                return clone, clones
        extra = locate.clone_at(path, pr)
        if extra:
            if all(c["path"] != extra["path"] for c in clones):
                clones = clones + [extra]
            return extra, clones
        return None, clones
    if len(clones) == 1:
        return clones[0], clones
    return None, clones


def _find_vloop_optional():
    try:
        return discover.find_vloop()
    except PrReviewError as e:
        if e.code == "vloop_missing":
            return None
        raise


def cmd_resolve(args):
    pr = parse(args.url)
    profile = None
    if pr["host"] == "github":
        meta = hosts.github_pr(pr["owner"], pr["repo"], pr["id"])
    else:
        profile = hosts.aws_profile()
        meta = hosts.codecommit_pr(pr["region"], profile, pr["id"])

    cwd = args.cwd or os.getcwd()
    clones = locate.find_clones(pr, cwd, locate.roots_from_env())
    explicit = getattr(args, "clone", None)
    clone, clones = _select_clone(pr, clones, explicit)

    vault = {"initialized": False, "vault_dir": None, "slug": None}
    vault_cli = None
    if explicit and clone is None:
        mode, reason = "visual", "no_clone"
    elif not clones:
        mode, reason = "visual", "no_clone"
    elif clone is None:
        mode, reason = "visual", "multiple_clones"
    else:
        vault_cli = discover.find_vault()
        if vault_cli is None:
            mode, reason = "visual", "vault_cli_missing"
        else:
            vault = _vault_state(vault_cli, clone["path"])
            mode, reason = ("local", "ok") if vault["initialized"] else ("visual", "no_vault")

    if mode == "local":
        vloop = discover.find_vloop()
    else:
        vloop = _find_vloop_optional()

    return {
        "contract": CONTRACT,
        "url": pr["url"],
        "host": pr["host"],
        "owner": pr["owner"],
        "repo": pr["repo"],
        "id": pr["id"],
        "region": pr["region"],
        "aws_profile": profile,
        "title": meta["title"],
        "description": meta["description"],
        "author": meta["author"],
        "base_ref": meta["base_ref"],
        "head_ref": meta["head_ref"],
        "base_fetch_ref": meta["base_fetch_ref"],
        "head_fetch_ref": meta["head_fetch_ref"],
        "base_sha": meta["base_sha"],
        "head_sha": meta["head_sha"],
        "merge_base": meta["merge_base"],
        "clones": clones,
        "clone": clone["path"] if clone else None,
        "vault": vault,
        "mode": mode,
        "reason": reason,
        "tools": {"vloop": vloop, "vault": vault_cli},
    }
