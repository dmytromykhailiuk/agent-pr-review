import json
import os
import unittest
from pathlib import Path

from _base import IsolatedTestCase

from prreviewlib import discover
from prreviewlib.errors import PrReviewError

VLOOP_OK = {"name": "agent-verify-loop", "version": "0.5.3", "contract": 1}
VAULT_V2 = {"name": "agent-vault", "version": "0.3.4", "contract": 2, "contracts": [1, 2]}


class DiscoverTestCase(IsolatedTestCase):
    def cache_dir(self, plugin, version, skill, marketplace="mkt"):
        return self.claude_dir / "plugins" / "cache" / marketplace / plugin / version / "skills" / skill / "bin"

    def install(self, name, payload, directory, raw=None):
        path = self.make_tool(name, directory=directory)
        self.set_canned(name, "stdout", raw if raw is not None else payload, directory=directory)
        return str(path)


class FindVloopTest(DiscoverTestCase):
    def cache(self, version, payload=VLOOP_OK):
        return self.install("vloop", payload, self.cache_dir("agent-verify-loop", version, "verify-loop"))

    def test_cache_only(self):
        path = self.cache("0.5.3")
        self.assertEqual(discover.find_vloop(), path)

    def test_newest_cache_version_wins_by_version_not_mtime(self):
        old = self.cache("0.5.3")
        new = self.cache("0.10.0")
        os.utime(old, (4_000_000_000, 4_000_000_000))
        self.assertEqual(discover.find_vloop(), new)

    def test_path_beats_cache(self):
        self.cache("0.5.3")
        on_path = self.install("vloop", VLOOP_OK, self.bin)
        self.assertEqual(discover.find_vloop(), on_path)

    def test_env_beats_path_and_cache(self):
        self.cache("0.5.3")
        self.install("vloop", VLOOP_OK, self.bin)
        env_tool = self.install("my-vloop", VLOOP_OK, self.root / "envtools")
        os.environ["VLOOP_CLI"] = env_tool
        self.assertEqual(discover.find_vloop(), env_tool)

    def test_failed_probes_fall_through(self):
        good = self.cache("0.5.3")
        os.environ["VLOOP_CLI"] = self.install("a", {"name": "agent-verify-loop", "contract": 2}, self.root / "e1")
        self.install("vloop", {"name": "other", "contract": 1}, self.bin)
        self.assertEqual(discover.find_vloop(), good)

    def test_not_json_and_non_executable_are_skipped(self):
        good = self.cache("0.5.3")
        os.environ["VLOOP_CLI"] = self.install("a", None, self.root / "e1", raw="vloop 1.0")
        self.install("vloop", VLOOP_OK, self.bin)
        (self.bin / "vloop").chmod(0o644)
        self.assertEqual(discover.find_vloop(), good)

    def test_short_name_vloop_is_accepted(self):
        path = self.cache("0.5.3", {"name": "vloop", "contract": 1})
        self.assertEqual(discover.find_vloop(), path)

    def test_missing_raises_vloop_missing(self):
        with self.assertRaises(PrReviewError) as cm:
            discover.find_vloop()
        self.assertEqual(cm.exception.code, "vloop_missing")
        self.assertIn("VLOOP_CLI", cm.exception.message)

    def test_probe_runs_version_json(self):
        self.cache("0.5.3")
        discover.find_vloop()
        self.assertEqual(self.calls("vloop"), [["version", "--json"]])


class FindVaultTest(DiscoverTestCase):
    def cache(self, version, payload=VAULT_V2):
        return self.install("vault", payload, self.cache_dir("agent-vault", version, "vault"))

    def test_missing_returns_none(self):
        self.assertIsNone(discover.find_vault())

    def test_cache_only_and_newest_version(self):
        self.cache("0.3.4")
        new = self.cache("0.3.10")
        self.assertEqual(discover.find_vault(), new)

    def test_order_agent_vault_cli_then_verify_vault_cli_then_path_then_cache(self):
        cache = self.cache("0.3.4")
        on_path = self.install("vault", VAULT_V2, self.bin)
        verify = self.install("v1", VAULT_V2, self.root / "e1")
        agent = self.install("v2", VAULT_V2, self.root / "e2")
        self.assertEqual(discover.find_vault(), on_path)
        os.environ["VERIFY_VAULT_CLI"] = verify
        self.assertEqual(discover.find_vault(), verify)
        os.environ["AGENT_VAULT_CLI"] = agent
        self.assertEqual(discover.find_vault(), agent)
        del os.environ["AGENT_VAULT_CLI"], os.environ["VERIFY_VAULT_CLI"]
        os.unlink(on_path)
        self.assertEqual(discover.find_vault(), cache)

    def test_contract_2_alone_or_in_contracts_list(self):
        self.assertTrue(self.cache("0.3.4", {"name": "agent-vault", "contract": 2}))
        self.assertIsNotNone(discover.find_vault())

    def test_contracts_list_containing_2_with_higher_primary(self):
        self.cache("0.4.0", {"name": "agent-vault", "contract": 3, "contracts": [2, 3]})
        self.assertIsNotNone(discover.find_vault())

    def test_contract_1_only_is_rejected(self):
        self.cache("0.2.0", {"name": "agent-vault", "contract": 1})
        self.assertIsNone(discover.find_vault())

    def test_foreign_vault_is_rejected(self):
        self.install("vault", {"name": "vault", "version": "1.15.0"}, self.bin)
        self.install("vault2", None, self.cache_dir("agent-vault", "0.3.4", "vault"), raw="Vault v1.15.0")
        self.assertIsNone(discover.find_vault())

    def test_rejected_candidate_falls_through_to_next(self):
        good = self.cache("0.3.4")
        os.environ["AGENT_VAULT_CLI"] = self.install("old", {"name": "agent-vault", "contract": 1}, self.root / "e1")
        self.assertEqual(discover.find_vault(), good)


if __name__ == "__main__":
    unittest.main()
