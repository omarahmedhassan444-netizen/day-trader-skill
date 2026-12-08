"""The NASDAQ pack's shape and its safety rules: twelve skills, the plugin, no order code, Python 3.8."""

import ast
import json
import os
import re
import unittest

from _load import FIX, PACK, ROOT, SKILLS

# skills on the way to an order carry the safety block
ORDER_PATH = ["nasdaq-data", "nasdaq-scanner", "nasdaq-entry", "nasdaq-exit", "nasdaq-timemachine",
              "nasdaq-budget", "nasdaq-risk", "nasdaq-broker", "nasdaq-alerts", "nasdaq-insiders"]
# broker and order APIs this pack never touches
ORDER_APIS = ["alpaca", "place_stock_order", "submit_order", "ibapi", "ib_insync", "robin_stocks", "tdameritrade",
              "schwab", "tradier", "webull", "/v2/orders", "api.etrade"]
V1_ONLY = ["trader-" + x for x in ("copycat", "screener", "tax", "rebalance")]   # built, so this file passes


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def pack_files(exts=(".md", ".py", ".json", ".txt", ".xml", ".atom")):
    for base, dirs, files in os.walk(PACK):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git", "trader-us")]
        for f in files:
            if f.endswith(exts):
                yield os.path.join(base, f)


def tools():
    for s in SKILLS:
        for f in sorted(os.listdir(os.path.join(PACK, s))):
            if f.endswith(".py"):
                yield s, f, os.path.join(PACK, s, f)


class Pack(unittest.TestCase):
    def test_twelve_skill_folders(self):
        found = sorted(d for d in os.listdir(PACK) if os.path.isfile(os.path.join(PACK, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(PACK, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            desc = " ".join(fm.split("description:", 1)[1].split("argument-hint:")[0].replace(">-", "").split())
            self.assertGreater(len(desc), 200, "%s description is too thin" % s)
            self.assertLess(len(desc), 1024, "%s description is too long for a skill" % s)
            self.assertGreater(len(text.splitlines()), 60, s)
            self.assertNotIn("\n\n\n", text, s)

    def test_every_command_in_a_skill_names_a_real_script(self):
        for s in SKILLS:
            _, text = frontmatter(os.path.join(PACK, s, "SKILL.md"))
            scripts = re.findall(r'\$\{CLAUDE_SKILL_DIR\}/([\w.\-/]+)', text)
            self.assertTrue(scripts, s)
            for rel in scripts:
                self.assertTrue(os.path.isfile(os.path.join(PACK, s, rel)), "%s names %s" % (s, rel))

    def test_order_path_skills_carry_the_safety_block(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(PACK, s, "SKILL.md"))
            low = " ".join(text.lower().split())
            for line in ("not financial advice", "yes", "paper", "never ask for logins, passwords, pins",
                         "the 5-minute rule", "late: skip it", "no options, margin borrowing, short selling"):
                self.assertIn(line, low, "%s: %s" % (s, line))

    def test_the_backtest_result_is_stated(self):
        # the rule lost money in its backtest; the pack says so where the user meets it
        for s in ("nasdaq-data", "nasdaq-scanner"):
            with open(os.path.join(PACK, s, "SKILL.md"), encoding="utf-8") as fh:
                text = fh.read()
            self.assertRegex(text, r"0\.06\d?R", s)
        with open(os.path.join(PACK, "README.md"), encoding="utf-8") as fh:
            self.assertIn("-0.063R", fh.read())

    def test_plugin_manifest(self):
        with open(os.path.join(PACK, ".claude-plugin", "plugin.json")) as fh:
            plugin = json.load(fh)
        self.assertEqual(plugin["name"], "nasdaq-trader")
        self.assertEqual(plugin["skills"], "./")
        self.assertIn("nasdaq-trader", plugin["repository"])
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json")) as fh:
            market = json.load(fh)
        self.assertEqual(market["name"], "nasdaq-trader")
        self.assertEqual([p["name"] for p in market["plugins"]], ["nasdaq-trader"])   # this pack, nothing else
        self.assertEqual(market["plugins"][0]["source"], "./")

    def test_standalone_no_other_tool_is_referenced(self):
        # its own project: no path, file or install line of any other tool pack
        other = ("day-" + "trader-skill", "trader-" + "egx", "egx_" + "data", "@day-" + "trader")
        for dirpath, dirnames, files in os.walk(PACK):
            dirnames[:] = [d for d in dirnames if d not in ("fixtures", ".git", "__pycache__")]
            for f in files:
                if not f.endswith((".py", ".md", ".json", ".txt")):
                    continue
                with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                    text = fh.read()
                for o in other:
                    self.assertNotIn(o, text, os.path.join(dirpath, f))

    def test_readme_has_the_install_and_every_skill(self):
        with open(os.path.join(PACK, "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        for line in ("/plugin install nasdaq-trader@nasdaq-trader", "python3 -m unittest discover -s tests",
                     "Cairo",
                     "Cboe One", "## Fine print", "not financial advice"):
            self.assertIn(line, readme)
        for s in SKILLS:
            self.assertIn("/" + s, readme, s)

    def test_safe_defaults_in_the_example_config(self):
        with open(os.path.join(PACK, "nasdaq-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg["require_paper_edge"], True)
        self.assertIs(cfg["require_stop"], True)
        self.assertIs(cfg["manual"], True)
        self.assertIs(cfg["earnings_blackout"], True)
        for k in ("allow_options", "allow_margin", "allow_short"):
            self.assertIs(cfg[k], False, k)
        self.assertEqual((cfg["no_entries_before"], cfg["no_entries_after"], cfg["flat_by"]),
                         ("09:35", "15:30", "15:50"))
        self.assertEqual(cfg["account_type"], "cash")
        self.assertEqual(cfg["sec_user_agent"], "")
        self.assertEqual(cfg["notify_ntfy_topic"], "")

    def test_no_order_api_and_no_credentials(self):
        for s, f, path in tools():
            with open(path, encoding="utf-8") as fh:
                low = fh.read().lower()
            for api in ORDER_APIS:
                self.assertNotIn(api, low, "%s/%s mentions %s" % (s, f, api))
            for word in ("getpass", "api_secret", "password=", "apca-api"):
                self.assertNotIn(word, low, "%s/%s" % (s, f))

    def test_only_stdlib_and_websocket(self):
        allowed_third_party = {"websocket"}
        local = {"us_data", "rule", "pool", "paper", "entry", "exit", "timemachine", "size", "check", "ticket",
                 "alerts", "scan", "news", "facts", "insiders", "backtest", "day", "update"}
        import sys
        std = set(getattr(sys, "stdlib_module_names", ())) or None
        for s, f, path in tools():
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module.split(".")[0]]
                for n in names:
                    if n in local or n in allowed_third_party or n == "__future__":
                        continue
                    if std is not None:
                        self.assertIn(n, std, "%s/%s imports %s" % (s, f, n))

    def test_every_tool_parses_as_python_3_8(self):
        for s, f, path in tools():
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            try:
                ast.parse(src, feature_version=(3, 8))
            except TypeError:       # Python 3.7 has no feature_version
                ast.parse(src)
            for bad in ("import zoneinfo", "from zoneinfo", ".removeprefix(", ".removesuffix(", "functools.cache)"):
                self.assertNotIn(bad, src, "%s/%s" % (s, f))
            self.assertNotRegex(src, r"(?m)^\s+match \w+.*:$", "%s/%s" % (s, f))
            for bad in ("list[", "dict[", "tuple[", "set["):
                self.assertNotRegex(src, r"(?<![\w.\"'])%s" % re.escape(bad), "%s/%s" % (s, f))

    def test_no_em_dashes_no_personal_email_no_v1_names(self):
        for path in pack_files():
            rel = os.path.relpath(path, PACK)
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if not path.startswith(FIX):
                self.assertNotIn("\u2014", text, rel)
            self.assertNotIn("jakeschincariol" + "@" + "gmail.com", text, rel)
            if not path.startswith(FIX):      # no real email address anywhere: examples use example.com
                for addr in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
                    self.assertTrue(addr.endswith("@example.com"), "%s: %s" % (rel, addr))
            if not rel.startswith("tests" + os.sep):
                for old in V1_ONLY:
                    self.assertNotIn(old, text, rel)

    def test_the_sec_gets_a_generic_name_by_default(self):
        with open(os.path.join(PACK, "nasdaq-data", "us_data.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"nasdaq-trader-skill personal-research admin@example.com"', src)

    def test_the_updater_only_knows_this_project(self):
        # it downloads this repository only and keeps the user's own folder
        with open(os.path.join(PACK, "nasdaq-data", "update.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('REPO = "omarahmedhassan444-netizen/nasdaq-trader"', src)
        self.assertIn('KEEP = ("trader-us/",)', src)


if __name__ == "__main__":
    unittest.main()
