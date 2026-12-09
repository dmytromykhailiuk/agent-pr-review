import argparse
import importlib
import json
import sys

from . import CONTRACT, __version__
from .errors import PrReviewError

EXIT_OK = 0
EXIT_ERROR = 2

HANDLERS = {
    "resolve": ("prlink", "cmd_resolve"),
    "prepare": ("prepare", "cmd_prepare"),
    "cleanup": ("prepare", "cmd_cleanup"),
    "task": ("tasks", "cmd_task"),
    "record": ("tasks", "cmd_record"),
    "render": ("render", "cmd_render"),
    "prune": ("prune", "cmd_prune"),
}


def cmd_version(args):
    return {"name": "agent-pr-review", "version": __version__, "contract": CONTRACT}


def build_parser():
    parser = argparse.ArgumentParser(prog="agent-pr-review", description="Review a pull request with a read-only HTML page.")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def command(name, help_text):
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("--json", action="store_true", help="print JSON (always the case; accepted for compatibility)")
        return p

    command("version", "print the CLI name, version and contract")

    p = command("resolve", "resolve a pull request link into PR JSON")
    p.add_argument("url")
    p.add_argument("--cwd", default=None, help="directory to search for clones from (default: the current directory)")
    p.add_argument("--clone", default=None, help="use this clone when several match")

    p = command("prepare", "create the workdir, fetch and diff (local) or build the remote diff (visual)")
    p.add_argument("--pr-file", required=True, help="PR JSON written by `resolve`")

    p = command("task", "write the task file of an agent")
    p.add_argument("role", choices=["vault", "visual-reviewer"])
    p.add_argument("--workdir", required=True)

    p = command("record", "validate an agent's final message or raw verdict JSON (stdin or --file) and store it")
    p.add_argument("role", choices=["vault", "reviewer"])
    p.add_argument("--workdir", required=True)
    p.add_argument("--file", default=None, help="read the verdict from this file instead of stdin")

    p = command("render", "write the read-only HTML review page")
    p.add_argument("--workdir", required=True)
    p.add_argument("--vloop-run", default=None, help="vloop run id whose judged findings are merged in")
    p.add_argument("--out", default=None, help="output directory (default: AGENT_PR_REVIEW_OUT or ~/pr-reviews)")

    p = command("cleanup", "remove the temporary worktree and the workdir")
    p.add_argument("--workdir", required=True)

    p = command("prune", "delete HTML reviews written by this plugin")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--auto", action="store_true", help="delete reviews older than AGENT_PR_REVIEW_KEEP_DAYS")
    group.add_argument("--all", action="store_true", help="delete every review")
    group.add_argument("--older-than-days", type=int, metavar="N", help="delete reviews older than N days")
    group.add_argument("--pr-url", metavar="URL", help="delete every review of this pull request")
    p.add_argument("--keep", default=None, help="absolute path of a review that must not be deleted")
    p.add_argument("--out", default=None, help="output directory (default: AGENT_PR_REVIEW_OUT or ~/pr-reviews)")
    p.add_argument("--dry-run", action="store_true", help="list what would be deleted")
    return parser


def _handler(command):
    module, func = HANDLERS[command]
    return getattr(importlib.import_module(f".{module}", __package__), func)


def _utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    _utf8_streams()
    args = build_parser().parse_args(argv)
    try:
        result = cmd_version(args) if args.command == "version" else _handler(args.command)(args)
    except PrReviewError as e:
        sys.stderr.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")
        return EXIT_ERROR
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return EXIT_OK
