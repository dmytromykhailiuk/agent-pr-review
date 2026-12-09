import contextlib
import io
import json
import subprocess
import sys
import types
import unittest
from unittest import mock

from _base import LIB, IsolatedTestCase

from prreviewlib import cli
from prreviewlib.errors import PrReviewError


def fake_module(name, **funcs):
    module = types.ModuleType(f"prreviewlib.{name}")
    for key, value in funcs.items():
        setattr(module, key, value)
    return module


def call_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class VersionTest(IsolatedTestCase):
    def test_version_json_matches_contract(self):
        res = self.run_cli("version", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.json(), {"name": "agent-pr-review", "version": "0.1.0", "contract": 1})

    def test_version_without_json_flag_still_prints_json(self):
        res = self.run_cli("version")
        self.assertEqual(res.json()["name"], "agent-pr-review")


class ArgumentErrorTest(IsolatedTestCase):
    def test_unknown_subcommand_exits_2(self):
        res = self.run_cli("bogus")
        self.assertEqual(res.returncode, 2)
        self.assertIn("invalid choice", res.stderr)

    def test_missing_subcommand_exits_2(self):
        self.assertEqual(self.run_cli().returncode, 2)

    def test_prune_requires_one_flag(self):
        res = self.run_cli("prune")
        self.assertEqual(res.returncode, 2)
        self.assertIn("required", res.stderr)

    def test_prune_refuses_two_exclusive_flags(self):
        for combo in (["--auto", "--all"], ["--all", "--older-than-days", "3"],
                      ["--pr-url", "https://github.com/o/r/pull/1", "--auto"]):
            res = self.run_cli("prune", *combo)
            self.assertEqual(res.returncode, 2, combo)
            self.assertIn("not allowed with", res.stderr)

    def test_prune_older_than_days_must_be_integer(self):
        self.assertEqual(self.run_cli("prune", "--older-than-days", "soon").returncode, 2)

    def test_required_options(self):
        for argv in (["prepare"], ["task", "vault"], ["record", "vault"], ["render"], ["cleanup"], ["resolve"]):
            self.assertEqual(self.run_cli(*argv).returncode, 2, argv)

    def test_role_choices(self):
        self.assertEqual(self.run_cli("task", "reviewer", "--workdir", "/x").returncode, 2)
        self.assertEqual(self.run_cli("record", "visual-reviewer", "--workdir", "/x").returncode, 2)


class ParserShapeTest(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(argv)

    def test_every_handler_has_a_subcommand(self):
        actions = [a for a in cli.build_parser()._actions if a.dest == "command"]
        self.assertEqual(set(actions[0].choices), set(cli.HANDLERS) | {"version"})

    def test_resolve(self):
        a = self.parse("resolve", "https://github.com/o/r/pull/1", "--cwd", "/p", "--clone", "/c", "--json")
        self.assertEqual((a.url, a.cwd, a.clone, a.json), ("https://github.com/o/r/pull/1", "/p", "/c", True))

    def test_prepare_task_record_cleanup(self):
        self.assertEqual(self.parse("prepare", "--pr-file", "/pr.json").pr_file, "/pr.json")
        a = self.parse("task", "visual-reviewer", "--workdir", "/w")
        self.assertEqual((a.role, a.workdir), ("visual-reviewer", "/w"))
        a = self.parse("record", "vault", "--workdir", "/w", "--file", "/v.json")
        self.assertEqual((a.role, a.workdir, a.file), ("vault", "/w", "/v.json"))
        self.assertIsNone(self.parse("record", "reviewer", "--workdir", "/w").file)
        self.assertEqual(self.parse("cleanup", "--workdir", "/w").workdir, "/w")

    def test_render(self):
        a = self.parse("render", "--workdir", "/w", "--vloop-run", "r1", "--out", "/o")
        self.assertEqual((a.workdir, a.vloop_run, a.out), ("/w", "r1", "/o"))
        a = self.parse("render", "--workdir", "/w")
        self.assertEqual((a.vloop_run, a.out), (None, None))

    def test_prune_flags(self):
        a = self.parse("prune", "--older-than-days", "7", "--keep", "/k.html", "--out", "/o", "--dry-run")
        self.assertEqual((a.older_than_days, a.keep, a.out, a.dry_run), (7, "/k.html", "/o", True))
        self.assertTrue(self.parse("prune", "--auto").auto)
        self.assertTrue(self.parse("prune", "--all").all)
        self.assertEqual(self.parse("prune", "--pr-url", "u").pr_url, "u")


class DispatchTest(IsolatedTestCase):
    def test_handler_result_is_printed_as_json(self):
        mod = fake_module("prepare", cmd_prepare=lambda args: {"workdir": "/w", "pr_file": args.pr_file})
        with mock.patch.dict(sys.modules, {"prreviewlib.prepare": mod}):
            rc, out, err = call_main(["prepare", "--pr-file", "/p.json", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"workdir": "/w", "pr_file": "/p.json"})
        self.assertEqual(err, "")

    def test_each_command_routes_to_its_function(self):
        for command, argv in {
            "resolve": ["resolve", "u"], "prepare": ["prepare", "--pr-file", "p"], "cleanup": ["cleanup", "--workdir", "w"],
            "task": ["task", "vault", "--workdir", "w"], "record": ["record", "vault", "--workdir", "w"],
            "render": ["render", "--workdir", "w"], "prune": ["prune", "--auto"],
        }.items():
            module, func = cli.HANDLERS[command]
            mod = fake_module(module, **{func: lambda args, c=command: {"ran": c}})
            with mock.patch.dict(sys.modules, {f"prreviewlib.{module}": mod}):
                rc, out, _ = call_main(argv)
            self.assertEqual((rc, json.loads(out)), (0, {"ran": command}))

    def test_pr_review_error_becomes_stderr_json_and_exit_2(self):
        def boom(args):
            raise PrReviewError("bad_url", "not a pull request link: x")

        mod = fake_module("prlink", cmd_resolve=boom)
        with mock.patch.dict(sys.modules, {"prreviewlib.prlink": mod}):
            rc, out, err = call_main(["resolve", "x", "--json"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertEqual(json.loads(err), {"error": "bad_url", "message": "not a pull request link: x"})

    def test_unknown_error_code_is_rejected(self):
        with self.assertRaises(ValueError):
            PrReviewError("nope", "x")

    def test_modules_are_imported_lazily(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import prreviewlib.cli;"
            "bad = [m for m in ('prlink', 'prepare', 'tasks', 'render', 'prune') if 'prreviewlib.' + m in sys.modules];"
            "sys.exit(1 if bad else 0)"
        )
        proc = subprocess.run([sys.executable, "-c", code, str(LIB)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
