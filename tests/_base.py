import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
CLI = REPO / "skills" / "review-pr" / "bin" / "agent-pr-review"
LIB = REPO / "skills" / "review-pr" / "lib"

if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

SCRUB_PREFIXES = (
    "HERDR_", "CLAUDE_", "ANTHROPIC_", "AGENT_PR_REVIEW_", "AGENT_VAULT_", "VERIFY_VAULT_", "VLOOP_",
    "GIT_", "XDG_", "AWS_", "GH_", "GITHUB_",
)
GIT_BIN = os.path.realpath(shutil.which("git") or "/usr/bin/git")

TOOL_PREAMBLE = """#!{python}
import json, os, sys
HERE = os.path.dirname(os.path.realpath(__file__))
NAME = {name!r}
LOG = {log!r}
DATA = os.path.join(HERE, NAME + ".data")
ARGV = sys.argv[1:]
with open(LOG, "a", encoding="utf-8") as _f:
    _f.write(json.dumps({{"tool": NAME, "argv": ARGV}}) + "\\n")
def canned(key, default=None):
    path = os.path.join(DATA, key)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    return default
def emit(key):
    sys.stdout.write(canned(key, ""))
def fail(message, code=1):
    sys.stderr.write(message)
    sys.exit(code)
def stdin():
    return sys.stdin.read()
"""

CANNED_RESPONSE = """
sys.stdout.write(canned("stdout", ""))
sys.stderr.write(canned("stderr", ""))
sys.exit(int(canned("exit", "0")))
"""


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)

    def error(self):
        return json.loads(self.stderr)


class IsolatedTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="agent-pr-review-test-")))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "home"
        self.tmp = self.root / "tmp"
        self.claude_dir = self.home / ".claude"
        self.bin = self.root / "bin"
        self.gitbin = self.root / "gitbin"
        self.work = self.root / "work"
        self.calls_log = self.root / "calls.log"
        for d in (self.home, self.tmp, self.claude_dir, self.bin, self.gitbin, self.work):
            d.mkdir(parents=True)
        os.symlink(GIT_BIN, self.gitbin / "git")
        self.gitconfig = self.home / ".gitconfig"
        self.gitconfig.write_text(
            "[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n"
            "[advice]\n\tdetachedHead = false\n[protocol \"file\"]\n\tallow = always\n",
            encoding="utf-8",
        )
        self.env = self.make_env()
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(SCRUB_PREFIXES)}
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            TMPDIR=str(self.tmp),
            CLAUDE_CONFIG_DIR=str(self.claude_dir),
            GIT_CONFIG_GLOBAL=str(self.gitconfig),
            GIT_CONFIG_NOSYSTEM="1",
            PATH=os.pathsep.join([str(self.bin), str(self.gitbin), "/usr/bin", "/bin"]),
            PYTHONDONTWRITEBYTECODE="1",
        )
        env.update(extra)
        return env

    def write(self, path, text="", mode=None):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if mode is not None:
            path.chmod(mode)
        return path

    def git(self, cwd, *args, check=True):
        proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=os.environ.copy())
        if check and proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
        return proc.stdout

    def make_repo(self, name, files=None, remote_url=None, remote="origin", parent=None, branch="main"):
        path = Path(parent or self.work) / name
        path.mkdir(parents=True)
        self.git(path, "init", "-q", "-b", branch)
        for rel, content in (files or {"README.md": "hello\n"}).items():
            self.write(path / rel, content)
        self.git(path, "add", "-A")
        self.git(path, "commit", "-q", "-m", "init")
        if remote_url:
            self.git(path, "remote", "add", remote, remote_url)
        return Path(os.path.realpath(path))

    def commit_files(self, repo, files, msg="change"):
        for rel, content in files.items():
            if content is None:
                (Path(repo) / rel).unlink()
            else:
                self.write(Path(repo) / rel, content)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", msg)
        return self.git(repo, "rev-parse", "HEAD").strip()

    def make_tool(self, name, script=CANNED_RESPONSE, directory=None):
        d = Path(directory or self.bin)
        d.mkdir(parents=True, exist_ok=True)
        path = d / name
        preamble = TOOL_PREAMBLE.format(python=sys.executable, name=name, log=str(self.calls_log))
        path.write_text(preamble + script, encoding="utf-8")
        path.chmod(0o755)
        return path

    def set_canned(self, tool, key, content, directory=None):
        data = Path(directory or self.bin) / f"{tool}.data"
        data.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        (data / key).write_text(text, encoding="utf-8")

    def calls(self, tool=None):
        if not self.calls_log.is_file():
            return []
        rows = [json.loads(line) for line in self.calls_log.read_text(encoding="utf-8").splitlines()]
        if tool is None:
            return [[r["tool"], *r["argv"]] for r in rows]
        return [r["argv"] for r in rows if r["tool"] == tool]

    def run_cli(self, *args, env=None, stdin=None, timeout=120, cwd=None, **extra_env):
        e = dict(env if env is not None else os.environ)
        e.update(extra_env)
        proc = subprocess.run(
            [sys.executable, str(CLI), *[str(a) for a in args]],
            env=e, input=stdin, capture_output=True, text=True, timeout=timeout, cwd=str(cwd or self.root),
        )
        return Result(proc)
