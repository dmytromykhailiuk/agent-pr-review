import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from _base import GIT_BIN, REPO, IsolatedTestCase

from prreviewlib import discover

FIXTURES = REPO / "tests" / "fixtures" / "contracts"
REAL_ENV = dict(os.environ)
DATA_RE = re.compile(r'<script id="apr-data">const DATA = (.*?);</script>', re.S)

GH_URL = "https://github.com/acme/payments/pull/7"
GH_REMOTE = "https://github.com/acme/payments.git"
CC_URL = ("https://eu-west-1.console.aws.amazon.com/codesuite/codecommit/repositories/payments-service/"
          "pull-requests/123/changes?region=eu-west-1")
CC_REMOTE = "codecommit::eu-west-1://payments-service"

VLOOP_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-verify-loop", "version": "0.5.3", "contract": 1}))
    sys.exit(0)
if ARGV[:1] == ["findings"]:
    emit("findings")
    sys.exit(0)
fail("unexpected vloop call", 3)
"""

VAULT_SCRIPT = """
if ARGV[:1] == ["version"]:
    sys.stdout.write(json.dumps({"name": "agent-vault", "version": "0.3.4", "contract": 2, "contracts": [1, 2]}))
elif ARGV[:1] == ["resolve"]:
    emit("resolve")
elif ARGV[:1] == ["guardrails"]:
    emit("guardrails")
elif ARGV[:1] == ["covering"]:
    emit("covering")
else:
    fail("unexpected vault call", 3)
"""

GH_SCRIPT = """
if ARGV[:2] == ["pr", "view"]:
    emit("view")
    sys.exit(0)
fail("unexpected gh call", 3)
"""

AWS_SCRIPT = """
if "get-pull-request" in ARGV:
    emit("pull-request")
    sys.exit(0)
fail("unexpected aws call", 3)
"""

GIT_LOGGER = """#!{python}
import json, os, sys
with open({log!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"cwd": os.getcwd(), "argv": sys.argv[1:]}}) + "\\n")
os.execv({git!r}, ["git", *sys.argv[1:]])
"""

GIT_WRITE_COMMANDS = frozenset({
    "checkout", "switch", "stash", "reset", "restore", "commit", "merge", "rebase", "pull", "clean", "add", "rm",
    "mv", "cherry-pick", "revert", "am", "apply", "branch", "tag", "update-ref", "clone", "init", "push",
})
VALUE_OPTIONS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path"})


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def find_live_vloop():
    try:
        return discover.find_vloop()
    except Exception:
        return None


def git_subcommand(argv):
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in VALUE_OPTIONS:
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        return arg
    return None


def vloop_hermetic_env(root, base):
    scrub = ("HERDR_", "CLAUDE_CODE_", "CLAUDE_PLUGIN_", "CODEX_", "VERIFY_", "AGENT_VAULT_", "CLAUDE_VAULT_",
             "VLOOP_")
    names = ("CLAUDE_PROJECT_DIR", "PW_MCP_CHROME_APP", "CLAUDECODE")
    env = {k: v for k, v in base.items() if not k.startswith(scrub) and k not in names}
    home = Path(env["HOME"])
    env.update({
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "VERIFY_STATE_DIR": str(root / "vloop-state"),
        "VERIFY_CONFIG": str(root / "vloop-config" / "config.json"),
        "VERIFY_TRANSCRIPTS_DIR": str(home / ".claude" / "projects"),
        "VLOOP_SESSION": "agent-pr-review-flow-test",
        "PATH": os.pathsep.join([os.path.dirname(sys.executable), env.get("PATH", "")]),
    })
    return env


class FlowTestCase(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "out"
        self.parent = self.root / "parent"
        self.parent.mkdir()
        self.git_log = self.root / "git-calls.log"
        self.gitlog_bin = self.root / "gitlog"
        self.gitlog_bin.mkdir()
        logger = self.gitlog_bin / "git"
        logger.write_text(GIT_LOGGER.format(python=sys.executable, log=str(self.git_log), git=GIT_BIN),
                          encoding="utf-8")
        logger.chmod(0o755)
        self.flow_env = self.make_env(
            AGENT_PR_REVIEW_OUT=str(self.out),
            PATH=os.pathsep.join([str(self.gitlog_bin), self.env["PATH"]]),
        )

    def build_origin(self, base_files, pr_files, main_files=None, name="seed", pull_ref="refs/pull/7/head",
                     pr_branch="feature/retry"):
        seed = self.make_repo(name, base_files)
        fork_sha = self.git(seed, "rev-parse", "HEAD").strip()
        origin = self.root / "origin.git"
        self.git(self.root, "clone", "-q", "--bare", str(seed), str(origin))
        self.git(seed, "checkout", "-q", "-b", pr_branch)
        head_sha = self.commit_files(seed, pr_files, "pr change")
        self.git(seed, "checkout", "-q", "main")
        base_sha = self.commit_files(seed, main_files, "main moves on") if main_files else fork_sha
        return {"seed": seed, "origin": origin, "merge_base": fork_sha, "head_sha": head_sha,
                "base_sha": base_sha, "pull_ref": pull_ref, "pr_branch": pr_branch}

    def publish_pr(self, info, with_pull_ref=True):
        seed, origin = info["seed"], info["origin"]
        self.git(seed, "push", "-q", str(origin), "main:refs/heads/main",
                 f"{info['pr_branch']}:refs/heads/{info['pr_branch']}")
        if with_pull_ref and info["pull_ref"]:
            self.git(origin, "update-ref", info["pull_ref"], info["head_sha"])

    def make_user_clone(self, info, remote_url, levels=("team", "projects", "pay-checkout")):
        path = self.parent.joinpath(*levels)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "clone", "-q", str(info["origin"]), str(path))
        self.git(path, "remote", "set-url", "origin", remote_url)
        return Path(os.path.realpath(path))

    def redirect_env(self, remote_url, origin, env=None):
        env = dict(env or self.flow_env)
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{origin}.insteadOf", GIT_CONFIG_VALUE_0=remote_url)
        return env

    def dirty_clone(self, clone, tracked):
        self.write(clone / tracked, (clone / tracked).read_text(encoding="utf-8") + "stashed edit\n")
        self.git(clone, "stash", "push", "-q", "-m", "user stash")
        self.write(clone / tracked, (clone / tracked).read_text(encoding="utf-8") + "uncommitted edit\n")
        self.write(clone / "notes" / "scratch.txt", "untracked user file\n")

    def install_fakes(self, gh_view=None, aws_pr=None, vault_resolve=None, guardrails=None, covering=None,
                      findings=None, vloop=True):
        if gh_view is not None:
            self.make_tool("gh", GH_SCRIPT)
            self.set_canned("gh", "view", gh_view)
        if aws_pr is not None:
            self.make_tool("aws", AWS_SCRIPT)
            self.set_canned("aws", "pull-request", aws_pr)
        self.make_tool("vault", VAULT_SCRIPT)
        self.set_canned("vault", "resolve", vault_resolve if vault_resolve is not None else {})
        self.set_canned("vault", "guardrails", guardrails if guardrails is not None else "")
        self.set_canned("vault", "covering", covering if covering is not None else "")
        if vloop:
            self.make_tool("vloop", VLOOP_SCRIPT)
            if findings is not None:
                self.set_canned("vloop", "findings", findings)

    def snapshot(self, clone):
        clone = Path(clone)

        def g(*args):
            return self.git(clone, "--no-optional-locks", *args)

        status = g("status", "--porcelain=v2", "--branch", "--untracked-files=all").splitlines()
        git_dir = Path(os.path.realpath(clone / g("rev-parse", "--git-dir").strip()))
        files = {}
        for path in sorted(clone.rglob("*")):
            if ".git" in path.relative_to(clone).parts or not path.is_file() or path.is_symlink():
                continue
            files[path.relative_to(clone).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        index = git_dir / "index"
        config = git_dir / "config"
        return {
            "status": [line for line in status if not line.startswith("# branch.ab ")],
            "head": g("rev-parse", "HEAD").strip(),
            "symbolic_head": g("symbolic-ref", "-q", "HEAD").strip(),
            "refs": g("for-each-ref", "refs/heads", "refs/tags", "refs/stash"),
            "stash": g("stash", "list"),
            "files": files,
            "index": hashlib.sha256(index.read_bytes()).hexdigest() if index.is_file() else None,
            "config": hashlib.sha256(config.read_bytes()).hexdigest(),
            "branch_ab": [line for line in status if line.startswith("# branch.ab ")],
            "remote_refs": g("for-each-ref", "refs/remotes"),
            "worktrees": g("worktree", "list", "--porcelain"),
            "objects": g("count-objects", "-v"),
        }

    TOLERATED = frozenset({"branch_ab", "remote_refs", "worktrees", "objects"})

    def assert_clone_untouched(self, before, after):
        changed = sorted(k for k in before if before[k] != after[k])
        unexpected = [k for k in changed if k not in self.TOLERATED]
        self.assertEqual(unexpected, [], {k: (before[k], after[k]) for k in unexpected})
        return changed

    def git_calls(self):
        if not self.git_log.is_file():
            return []
        return [json.loads(line) for line in self.git_log.read_text(encoding="utf-8").splitlines()]

    def git_writes_in(self, clone):
        clone = os.path.realpath(clone)
        hits = []
        for call in self.git_calls():
            argv = call["argv"]
            target = os.path.realpath(call["cwd"])
            if "-C" in argv:
                target = os.path.realpath(os.path.join(target, argv[argv.index("-C") + 1]))
            if target != clone and not target.startswith(clone + os.sep):
                continue
            sub = git_subcommand(argv)
            if sub in GIT_WRITE_COMMANDS or (sub == "worktree" and "add" not in argv and "remove" not in argv
                                             and "prune" not in argv and "list" not in argv):
                hits.append(argv)
        return hits

    def cli(self, *args, env=None, stdin=None, expect=0):
        result = self.run_cli(*args, env=env or self.flow_env, stdin=stdin)
        if expect is not None:
            self.assertEqual(result.returncode, expect,
                             f"{' '.join(map(str, args))}\nstdout: {result.stdout}\nstderr: {result.stderr}")
        return result

    def step(self, *args, env=None, stdin=None):
        return self.cli(*args, env=env, stdin=stdin).json()

    def resolve(self, url, env=None, clone=None):
        args = ["resolve", url, "--cwd", str(self.parent), "--json"]
        if clone:
            args += ["--clone", str(clone)]
        pr = self.step(*args, env=env)
        pr_file = self.root / "pr-resolved.json"
        pr_file.write_text(json.dumps(pr), encoding="utf-8")
        return pr, pr_file

    def prepare(self, pr_file, env=None, expect=0):
        return self.cli("prepare", "--pr-file", pr_file, "--json", env=env, expect=expect)

    def payload(self, html_path):
        html = Path(html_path).read_text(encoding="utf-8")
        m = DATA_RE.search(html)
        self.assertIsNotNone(m, "the rendered HTML has no data script")
        return json.loads(m.group(1))

    def workdirs(self):
        parent = self.tmp / "agent-pr-review"
        return sorted(p for p in parent.iterdir()) if parent.is_dir() else []

    @staticmethod
    def new_lines(payload_file):
        lines = set()
        for hunk in payload_file.get("hunks") or []:
            for line in hunk["lines"]:
                if line.get("new"):
                    lines.add(line["new"])
        return lines

    @staticmethod
    def rewrite_findings(judge, mapping):
        data = copy.deepcopy(judge)
        for item in data.get("findings", []) + data.get("suggestions", []):
            key = (item.get("file"), item.get("line"))
            if key in mapping:
                item["file"], item["line"] = mapping[key]
        return data
