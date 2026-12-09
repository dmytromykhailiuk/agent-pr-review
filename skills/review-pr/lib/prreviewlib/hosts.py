import os

from .errors import PrReviewError
from .util import run_aws, run_gh

GITHUB_FIELDS = "number,title,body,author,baseRefName,headRefName,baseRefOid,headRefOid,url"
AWS_PROFILE_ENVS = ("AGENT_PR_REVIEW_AWS_PROFILE", "AWS_PROFILE")
BRANCH_PREFIX = "refs/heads/"


def aws_profile():
    for name in AWS_PROFILE_ENVS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def strip_heads(ref):
    return ref[len(BRANCH_PREFIX):] if ref.startswith(BRANCH_PREFIX) else ref


def author_from_arn(arn):
    if not arn:
        return ""
    tail = arn.rsplit("/", 1)[-1] if "/" in arn else arn.rsplit(":", 1)[-1]
    return tail


def _require(data, keys, source):
    missing = [k for k in keys if not data.get(k)]
    if missing:
        raise PrReviewError("fetch_failed", f"{source} response has no {', '.join(missing)}")


def github_pr(owner, repo, number):
    data = run_gh(
        ["pr", "view", str(number), "--repo", f"{owner}/{repo}", "--json", GITHUB_FIELDS], json=True
    )
    if not isinstance(data, dict):
        raise PrReviewError("fetch_failed", "gh pr view returned an unexpected document")
    _require(data, ("baseRefName", "headRefName", "baseRefOid", "headRefOid"), "gh pr view")
    return {
        "url": data.get("url") or "",
        "title": data.get("title") or "",
        "description": data.get("body") or "",
        "author": (data.get("author") or {}).get("login") or "",
        "base_ref": data["baseRefName"],
        "head_ref": data["headRefName"],
        "base_fetch_ref": data["baseRefName"],
        "head_fetch_ref": f"pull/{number}/head",
        "base_sha": data["baseRefOid"],
        "head_sha": data["headRefOid"],
        "merge_base": None,
    }


def codecommit_pr(region, profile, pr_id):
    data = run_aws(
        ["codecommit", "get-pull-request", "--pull-request-id", str(pr_id)], region, profile
    )
    pull = data.get("pullRequest") if isinstance(data, dict) else None
    targets = (pull or {}).get("pullRequestTargets") or []
    if not pull or not targets:
        raise PrReviewError("fetch_failed", "aws codecommit get-pull-request returned no pull request target")
    target = targets[0]
    _require(
        target,
        ("sourceReference", "destinationReference", "sourceCommit", "destinationCommit"),
        "aws codecommit get-pull-request",
    )
    return {
        "url": "",
        "title": pull.get("title") or "",
        "description": pull.get("description") or "",
        "author": author_from_arn(pull.get("authorArn")),
        "base_ref": strip_heads(target["destinationReference"]),
        "head_ref": strip_heads(target["sourceReference"]),
        "base_fetch_ref": target["destinationReference"],
        "head_fetch_ref": target["sourceReference"],
        "base_sha": target["destinationCommit"],
        "head_sha": target["sourceCommit"],
        "merge_base": target.get("mergeBase") or None,
    }
