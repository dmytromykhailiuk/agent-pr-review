import json
import os
import re
import shutil
from pathlib import Path

from .errors import CommandError, PrReviewError
from .util import run

PROBE_TIMEOUT_S = 10

VLOOP_ENV = ("VLOOP_CLI",)
VLOOP_NAMES = ("vloop", "agent-verify-loop")
VLOOP_CONTRACT = 1
VAULT_ENV = ("AGENT_VAULT_CLI", "VERIFY_VAULT_CLI")
VAULT_NAME = "agent-vault"
VAULT_CONTRACT = 2


def claude_home():
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def _version_key(name):
    return tuple(int(p) for p in re.findall(r"\d+", name)) or (0,)


def _executable(p):
    return p.is_file() and os.access(p, os.X_OK)


def _cache_candidates(plugin, skill, cli):
    cache = claude_home() / "plugins" / "cache"
    if not cache.is_dir():
        return []
    found = [p for p in cache.glob(f"*/{plugin}/*/skills/{skill}/bin/{cli}") if p.is_file()]
    return sorted(found, key=lambda p: (_version_key(p.parents[3].name), p.stat().st_mtime), reverse=True)


def candidates(cli, env_vars, plugin, skill):
    out = []
    for name in env_vars:
        value = os.environ.get(name)
        if value:
            out.append(Path(value).expanduser())
    on_path = shutil.which(cli)
    if on_path:
        out.append(Path(on_path))
    out += _cache_candidates(plugin, skill, cli)
    return out


def probe(path):
    try:
        data = json.loads(run([str(path), "version", "--json"], check=False, timeout=PROBE_TIMEOUT_S))
    except (CommandError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _contract(data):
    try:
        return int(data.get("contract"))
    except (TypeError, ValueError):
        return None


def _vloop_ok(data):
    return data.get("name") in VLOOP_NAMES and _contract(data) == VLOOP_CONTRACT


def _vault_ok(data):
    if data.get("name") != VAULT_NAME:
        return False
    supported = data.get("contracts")
    if isinstance(supported, list) and VAULT_CONTRACT in supported:
        return True
    return _contract(data) == VAULT_CONTRACT


def _find(cands, accept):
    seen = set()
    for cand in cands:
        key = str(cand)
        if key in seen or not _executable(cand):
            continue
        seen.add(key)
        data = probe(cand)
        if data is not None and accept(data):
            return key
    return None


def find_vloop():
    found = _find(candidates("vloop", VLOOP_ENV, "agent-verify-loop", "verify-loop"), _vloop_ok)
    if not found:
        raise PrReviewError(
            "vloop_missing",
            "vloop (the agent-verify-loop plugin, contract 1) was not found: install agent-verify-loop or set VLOOP_CLI.",
        )
    return found


def find_vault():
    return _find(candidates("vault", VAULT_ENV, "agent-vault", "vault"), _vault_ok)
