import json as jsonlib
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .errors import CommandError, PrReviewError

DIFF_FLAGS = [
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "-M",
    "-U3",
    "--ignore-submodules",
]

OUT_DIR_ENV = "AGENT_PR_REVIEW_OUT"
DEFAULT_OUT_DIR = "~/pr-reviews"
GIT_TIMEOUT_S = 300
TOOL_TIMEOUT_S = 300

_UNSET = object()


def run(cmd, cwd=None, input=None, check=True, env=None, timeout=None):
    cmd = [str(c) for c in cmd]
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, input=input, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            stdin=None if input is not None else subprocess.DEVNULL,
        )
    except FileNotFoundError as e:
        raise CommandError(cmd, 127, "", str(e), missing=True) from None
    except PermissionError as e:
        raise CommandError(cmd, 126, "", str(e), missing=True) from None
    except subprocess.TimeoutExpired:
        raise CommandError(cmd, 124, "", f"timed out after {timeout}s") from None
    if check and proc.returncode != 0:
        raise CommandError(cmd, proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


def git_env():
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_EXTERNAL_DIFF"):
        env.pop(key, None)
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat", PAGER="cat", GIT_TERMINAL_PROMPT="0")
    return env


def run_git(repo, args):
    return run(["git", "-c", "core.quotePath=false", *args], cwd=str(repo), env=git_env(), timeout=GIT_TIMEOUT_S)


_GH_AUTH = re.compile(
    r"not logged in|not logged into|gh auth login|bad credentials|http 401|authentication required|"
    r"requires authentication|GH_TOKEN|GITHUB_TOKEN",
    re.IGNORECASE,
)
_GH_NOT_FOUND = re.compile(r"http 404|not found|could not resolve to|no pull requests? found", re.IGNORECASE)

_AWS_AUTH = re.compile(
    r"ExpiredToken|Unable to locate credentials|\bSSO\b|InvalidClientTokenId|UnrecognizedClientException|"
    r"token has expired|security token included in the request is (?:expired|invalid)|"
    r"profile.*could not be found|SignatureDoesNotMatch",
    re.IGNORECASE,
)
_AWS_NOT_FOUND = re.compile(
    r"PullRequestDoesNotExist|RepositoryDoesNotExist|PullRequestIdRequired|InvalidPullRequestId", re.IGNORECASE
)


def _tool_env(extra):
    env = dict(os.environ)
    env.update(extra)
    return env


def run_gh(args, json=False):
    cmd = ["gh", *args]
    env = _tool_env({"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1", "GH_PAGER": "cat"})
    try:
        out = run(cmd, env=env, timeout=TOOL_TIMEOUT_S)
    except CommandError as e:
        if e.missing:
            raise PrReviewError("gh_missing", "The GitHub CLI `gh` is not installed or not on PATH.") from None
        if _GH_AUTH.search(e.stderr):
            raise PrReviewError("gh_auth", f"gh is not authenticated: run `gh auth login`. {e.stderr.strip()}") from None
        if _GH_NOT_FOUND.search(e.stderr):
            raise PrReviewError("pr_not_found", f"GitHub reports the pull request was not found: {e.stderr.strip()}") from None
        raise PrReviewError("fetch_failed", f"gh {' '.join(args[:2])} failed: {e.stderr.strip() or e.stdout.strip()}") from None
    if not json:
        return out
    try:
        return jsonlib.loads(out)
    except ValueError:
        raise PrReviewError("fetch_failed", f"gh {' '.join(args[:2])} returned invalid JSON") from None


def run_aws(service_args, region, profile):
    cmd = ["aws", *service_args, "--output", "json"]
    if region:
        cmd += ["--region", region]
    if profile:
        cmd += ["--profile", profile]
    env = _tool_env({"AWS_PAGER": "", "AWS_CLI_AUTO_PROMPT": "off"})
    try:
        out = run(cmd, env=env, timeout=TOOL_TIMEOUT_S)
    except CommandError as e:
        if e.missing:
            raise PrReviewError("aws_missing", "The AWS CLI `aws` is not installed or not on PATH.") from None
        if _AWS_NOT_FOUND.search(e.stderr):
            raise PrReviewError("pr_not_found", f"CodeCommit reports the pull request was not found: {e.stderr.strip()}") from None
        if _AWS_AUTH.search(e.stderr):
            login = f"aws sso login --profile {profile}" if profile else "aws sso login --profile <profile>"
            raise PrReviewError("aws_auth", f"AWS credentials are missing or expired: run `{login}`. {e.stderr.strip()}") from None
        raise PrReviewError("fetch_failed", f"aws {' '.join(service_args[:2])} failed: {e.stderr.strip() or e.stdout.strip()}") from None
    if not out.strip():
        return {}
    try:
        return jsonlib.loads(out)
    except ValueError:
        raise PrReviewError("fetch_failed", f"aws {' '.join(service_args[:2])} returned invalid JSON") from None


def out_dir(override=None):
    raw = override or os.environ.get(OUT_DIR_ENV) or DEFAULT_OUT_DIR
    return Path(os.path.abspath(os.path.expanduser(str(raw))))


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    binary = isinstance(data, (bytes, bytearray))
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
            f.write(data)
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path, data):
    atomic_write(path, jsonlib.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path, default=_UNSET):
    try:
        return jsonlib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if default is _UNSET:
            raise
        return default
