"""Shared helpers for the NASDAQ pack's tests: load a tool by path, run one as a command."""

import importlib.util
import os
import subprocess
import sys
import tempfile

PACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))      # .../day-trader-skill/nasdaq
ROOT = os.path.dirname(PACK)                                            # .../day-trader-skill
FIX = os.path.join(PACK, "tests", "fixtures")
DAY = os.path.join(FIX, "day")           # 2026-12-07: 5-minute and daily bars for five NASDAQ stocks
SKILLS = ["nasdaq-data", "nasdaq-scanner", "nasdaq-news", "nasdaq-entry", "nasdaq-exit", "nasdaq-timemachine",
          "nasdaq-budget", "nasdaq-risk", "nasdaq-broker", "nasdaq-alerts", "nasdaq-analyst", "nasdaq-insiders"]

_WORK = tempfile.mkdtemp(prefix="nasdaq-tests-")
os.environ["NASDAQ_TRADER_DIR"] = _WORK      # nothing a test runs touches the user's trader-us/
sys.path.insert(0, os.path.join(PACK, "nasdaq-data"))


def load(folder, name):
    path = os.path.join(PACK, folder, name + ".py")
    spec = importlib.util.spec_from_file_location("nasdaq_" + name.replace("-", "_"), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(folder, name, args, work, check=True):
    """Run a tool as the user would, with its files in work. -> (exit code, stdout + stderr)."""
    env = dict(os.environ)
    env["NASDAQ_TRADER_DIR"] = work
    env.pop("NTFY_TOPIC", None)
    p = subprocess.run([sys.executable, os.path.join(PACK, folder, name + ".py")] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=work, timeout=300)
    out = p.stdout.decode("utf-8", "replace")
    if check and p.returncode not in (0, 1):
        raise AssertionError("%s %s exited %d:\n%s" % (name, " ".join(args), p.returncode, out))
    return p.returncode, out


def workdir():
    return tempfile.mkdtemp(prefix="nasdaq-work-")
