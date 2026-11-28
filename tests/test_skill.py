"""End-to-end and unit tests for flagsmith-flag-hygiene.

The end-to-end tests run the real `flagsmith` CLI binary against tests/mock_flagsmith.py,
on a fresh git copy of demo-app/. Set FH_FLAGSMITH_BIN or put `flagsmith` on PATH.

    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings

warnings.simplefilter("ignore", ResourceWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SKILL = os.path.join(REPO, "skills", "flagsmith-flag-hygiene")
FH = os.path.join(SKILL, "scripts", "fh.py")
SEED = os.path.join(REPO, "demo-app", "flagsmith-seed.json")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(SKILL, "scripts"))

from mock_flagsmith import MockFlagsmith  # noqa: E402
from fhlib import codemod, core  # noqa: E402

HAVE_CLI = bool(os.environ.get("FH_FLAGSMITH_BIN") or shutil.which("flagsmith"))


def make_demo(dst: str, mutate=None):
    shutil.copytree(os.path.join(REPO, "demo-app"), dst, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    os.remove(os.path.join(dst, "flagsmith-seed.json"))
    if mutate:
        mutate(dst)
    for c in (["init", "-q", "-b", "main"], ["config", "user.name", "Test"], ["config", "user.email", "t@example.com"],
              ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", dst, *c], check=True, capture_output=True)


class Base(unittest.TestCase):
    seed = SEED

    def setUp(self):
        if not HAVE_CLI:
            self.skipTest("flagsmith CLI not installed")
        self.tmp = tempfile.mkdtemp(prefix="fh-test-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.mock = MockFlagsmith(self.seed).__enter__()
        self.repo = os.path.join(self.tmp, "shop")
        make_demo(self.repo, getattr(self, "mutate", None))

    def tearDown(self):
        if hasattr(self, "mock"):
            self.mock.__exit__(None, None, None)
            shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith("FLAGSMITH_")}
        e.update(self.mock.env())
        e["HOME"] = self.home
        e.update(extra)
        return e

    def fh(self, *args, check=None, **extra):
        p = subprocess.run([sys.executable, "-u", FH, *args], cwd=self.repo, capture_output=True, text=True,
                           env=self.env(**extra), stdin=subprocess.DEVNULL, timeout=300)
        if check is not None:
            self.assertEqual(p.returncode, check, p.stdout + p.stderr)
        return p

    def approve_via_tty(self, pid: str, answer: str | None = None) -> tuple[int, str]:
        """Run `fh approve` on a pseudo-terminal, the way a person would, and type the answer."""
        env = self.env()
        pid_, master = pty.fork()
        if pid_ == 0:  # child: a real controlling terminal, like a person's shell
            os.chdir(self.repo)
            os.execve(sys.executable, [sys.executable, "-u", FH, "approve", pid], env)
        out = b""
        deadline = time.time() + 30
        sent = False
        while time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
                if not sent and b"Type the plan id" in out:
                    os.write(master, ((answer if answer is not None else pid) + "\n").encode())
                    sent = True
        _, status = os.waitpid(pid_, 0)
        os.close(master)
        return os.waitstatus_to_exitcode(status), out.decode(errors="replace")

    def _plan(self):
        self.fh("plan", "--resolve", "recommendations_v2=finish", check=0)
        return self.plan_id()

    def _hand_edit(self):
        import re
        for f, name in (("src/checkout.js", "legacyCheckout"), ("src/search.js", "legacySearch")):
            p = os.path.join(self.repo, f)
            s = open(p).read()
            open(p, "w").write(re.sub(r"(export )?function %s\(.*?\n}\n\n" % name, "", s, flags=re.S))

    def plan_id(self):
        return open(os.path.join(self.repo, ".flag-hygiene", "latest")).read().strip()

    def scan_rows(self):
        p = self.fh("scan", "--json", check=0)
        return {r["flag"]: r for r in json.loads(p.stdout)}


class TestInventory(Base):
    def test_verdicts_on_demo(self):
        rows = self.scan_rows()
        v = {k: r["verdict"] for k, r in rows.items()}
        self.assertEqual(v["new_checkout"], "STALE")
        self.assertEqual(v["legacy_search"], "STALE")
        self.assertEqual(v["free_shipping_threshold"], "STALE")
        self.assertEqual(v["promo_banner_2025"], "ORPHAN")
        self.assertEqual(v["old_onboarding"], "ORPHAN")
        self.assertEqual(v["recommendations_v2"], "DRIFT")
        self.assertEqual(v["dark_mode"], "KEEP")          # changed 2 days ago
        self.assertEqual(v["payments_kill_switch"], "KEEP")  # permanent tag
        self.assertEqual(v["gift_cards"], "MISSING")      # read in code, not in Flagsmith

    def test_scan_is_read_only(self):
        self.fh("scan", check=0)
        self.fh("plan", "--resolve", "recommendations_v2=finish", check=0)
        self.assertEqual(self.mock.state.writes, [])

    def test_threshold_controls_staleness(self):
        rows = self.fh("scan", "--json", "--stale-after", "365d", check=0)
        v = {r["flag"]: r["verdict"] for r in json.loads(rows.stdout)}
        self.assertEqual(v["new_checkout"], "KEEP")
        self.assertEqual(v["promo_banner_2025"], "KEEP")


class TestPlantedStale(Base):
    """Positive control: a flag planted as stale must be caught; the same flag changed recently must not."""

    def planted(self, age_days):
        with open(SEED) as fh:
            seed = json.load(fh)
        seed["features"].append({"name": "planted_stale_flag", "age_days": age_days,
                                 "states": {"*": {"enabled": True, "value": None}}})
        path = os.path.join(tempfile.mkdtemp(prefix="fh-seed-"), "seed.json")
        with open(path, "w") as fh:
            json.dump(seed, fh)
        return path

    def mutate(self, d):
        with open(os.path.join(d, "src", "planted.js"), "w") as fh:
            fh.write("export const p = (flags) => flags.isFeatureEnabled('planted_stale_flag');\n")

    def test_planted_stale_caught(self):
        self.mock.__exit__(None, None, None)
        self.mock = MockFlagsmith(self.planted(45)).__enter__()
        self.assertEqual(self.scan_rows()["planted_stale_flag"]["verdict"], "STALE")

    def test_control_fresh_flag_not_stale(self):
        self.mock.__exit__(None, None, None)
        self.mock = MockFlagsmith(self.planted(1)).__enter__()
        self.assertEqual(self.scan_rows()["planted_stale_flag"]["verdict"], "KEEP")


class TestPlantedOrphan(Base):
    """Positive control: removing the only code reference turns a STALE flag into an ORPHAN."""

    def test_control_referenced(self):
        self.assertEqual(self.scan_rows()["dark_mode"]["verdict"], "KEEP")
        self.assertEqual(self.scan_rows()["new_checkout"]["verdict"], "STALE")

    def test_planted_orphan_caught(self):
        for f in ("src/checkout.js", "api/pricing.py", "test/shop.test.js", "test/test_pricing.py",
                  ".github/workflows/deploy.yml"):
            p = os.path.join(self.repo, f)
            open(p, "w").write(open(p).read().replace("new_checkout", "renamed_checkout"))
        self.assertEqual(self.scan_rows()["new_checkout"]["verdict"], "ORPHAN")

    def test_dynamic_key_blocks_orphan(self):
        for f in ("src/checkout.js", "api/pricing.py", "test/shop.test.js", "test/test_pricing.py",
                  ".github/workflows/deploy.yml"):
            p = os.path.join(self.repo, f)
            open(p, "w").write(open(p).read().replace("new_checkout", "renamed_checkout"))
        with open(os.path.join(self.repo, "src", "dyn.js"), "w") as fh:
            fh.write("export const d = (flags, k) => flags.isFeatureEnabled(`new_${k}`);\n")
        r = self.scan_rows()["new_checkout"]
        self.assertEqual(r["verdict"], "KEEP")
        self.assertIn("dynamic key", r["why"])


class TestGate(Base):
    """Nothing touches Flagsmith without a person's approval at a terminal."""

    def test_apply_without_approval_refused(self):
        pid = self._plan()
        p = self.fh("apply", pid, check=4)
        self.assertIn("not approved", p.stdout)
        self.assertEqual(self.mock.state.writes, [])

    def test_agent_cannot_approve_without_tty(self):
        pid = self._plan()
        p = self.fh("approve", pid, check=3)
        self.assertIn("interactive terminal", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".flag-hygiene", f"approval-{pid}.json")))
        self.fh("apply", pid, check=4)
        self.assertEqual(self.mock.state.writes, [])

    def test_wrong_answer_does_not_approve(self):
        pid = self._plan()
        rc, out = self.approve_via_tty(pid, answer="yes")
        self.assertEqual(rc, 1, out)
        self.fh("apply", pid, check=4)
        self.assertEqual(self.mock.state.writes, [])

    def test_edited_plan_refused(self):
        pid = self._plan()
        rc, out = self.approve_via_tty(pid)
        self.assertEqual(rc, 0, out)
        path = os.path.join(self.repo, ".flag-hygiene", f"plan-{pid}.json")
        plan = json.load(open(path))
        plan["actions"][0]["serve"]["enabled"] = not plan["actions"][0]["serve"]["enabled"]
        json.dump(plan, open(path, "w"))
        p = self.fh("apply", pid, check=4)
        self.assertIn("edited", p.stdout)
        self.assertEqual(self.mock.state.writes, [])

    def test_code_must_be_clean_first(self):
        pid = self._plan()
        self.assertEqual(self.approve_via_tty(pid)[0], 0)
        p = self.fh("apply", pid, check=4)
        self.assertIn("code still reads", p.stdout)
        self.assertEqual(self.mock.state.writes, [])

    def test_change_after_plan_refused(self):
        pid = self._plan()
        self.assertEqual(self.approve_via_tty(pid)[0], 0)
        self.fh("code", pid)
        self._hand_edit()
        self.fh("verify", pid, check=0)
        # someone flips a flag in Production after the plan was approved
        st = self.mock.state
        prod = next(e for e in st.envs if e["name"] == "Production")
        fid = next(f["id"] for f in st.features if f["name"] == "promo_banner_2025")
        st.states[(prod["id"], fid)]["enabled"] = False
        p = self.fh("apply", pid, check=4)
        self.assertIn("changed since the plan", p.stdout)
        self.assertEqual(st.writes, [])

    def test_write_guard_in_cli_wrapper(self):
        sys.path.insert(0, os.path.join(SKILL, "scripts"))
        from fhlib import cli
        with self.assertRaises(PermissionError):
            cli.run(["feature", "update", "x", "--archive"])



class TestEndToEnd(Base):
    def test_full_job_and_rollback(self):
        pid = self._plan()
        p = self.fh("code", pid)
        self.assertEqual(p.returncode, 10, p.stdout)          # dead helpers handed to the agent
        self.assertIn("legacyCheckout", p.stdout)
        p = self.fh("verify", pid, "--prune", check=0)       # deterministic removal of the dead helpers
        self.assertIn("pruned legacyCheckout", p.stdout)
        self.assertIn("VERIFIED", p.stdout)
        branch = subprocess.run(["git", "-C", self.repo, "branch", "--show-current"], capture_output=True,
                                text=True).stdout.strip()
        self.assertEqual(branch, f"flag-hygiene/{pid}")
        npm = subprocess.run(["npm", "test", "--silent"], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(npm.returncode, 0, npm.stdout + npm.stderr)
        self.assertEqual(self.mock.state.writes, [])           # code step never writes to Flagsmith
        self.assertEqual(self.approve_via_tty(pid)[0], 0)
        p = self.fh("apply", pid, check=0)
        self.assertIn("Archived 7/7", p.stdout)
        st = self.mock.state
        self.assertEqual({f["name"] for f in st.features if f["is_archived"]},
                         {"new_checkout", "legacy_search", "free_shipping_threshold", "promo_banner_2025",
                          "old_onboarding", "recommendations_v2", "checkout_cta"})
        # the A/B test: completed with the winner, winner served everywhere, variant weights at 0
        x = next(x for x in st.experiments if x["name"] == "Checkout button copy")
        self.assertEqual((x["status"], x["rollout_decision"]), ("completed", "variant"))
        cta = next(f for f in st.features if f["name"] == "checkout_cta")
        for e in st.envs:
            self.assertEqual(st.states[(e["id"], cta["id"])]["feature_state_value"], "buy_now")
            self.assertEqual(set(st.states[(e["id"], cta["id"])]["weights"].values()), {0.0})
        self.assertEqual(next(x for x in st.experiments if x["name"] == "Search box placeholder")["status"], "running")
        prod = next(e for e in st.envs if e["name"] == "Production")
        fid = next(f["id"] for f in st.features if f["name"] == "recommendations_v2")
        self.assertTrue(st.states[(prod["id"], fid)]["enabled"])  # rollout finished in Production
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".flag-hygiene", f"rollback-{pid}.sh")))
        p = self.fh("rollback", pid, check=0)
        self.assertIn("match the pre-apply snapshot", p.stdout)
        self.assertFalse(any(f["is_archived"] for f in st.features))
        self.assertFalse(st.states[(prod["id"], fid)]["enabled"])
        for e in st.envs:   # A/B flag back to its pre-apply value
            self.assertEqual(st.states[(e["id"], cta["id"])]["feature_state_value"], "control")
        # dry-run of a fresh plan lists writes and sends none
        n = len(st.writes)
        self.fh("apply", pid, "--dry-run", check=0)
        self.assertEqual(len(st.writes), n)


class TestExperiment(Base):
    """A/B tests: ship only the winner Flagsmith's result supports; never pick one."""

    def seed_with(self, **results):
        with open(SEED) as fh:
            seed = json.load(fh)
        for f in seed["features"]:
            if f["name"] in results:
                f["experiment"]["results"], f["experiment"]["srm"] = results[f["name"]]
        path = os.path.join(tempfile.mkdtemp(prefix="fh-seed-"), "seed.json")
        with open(path, "w") as fh:
            json.dump(seed, fh)
        self.mock.__exit__(None, None, None)
        self.mock = MockFlagsmith(path).__enter__()

    def test_clear_winner_is_planned(self):
        self.fh("plan", "--resolve", "recommendations_v2=finish", check=0)
        plan = json.load(open(os.path.join(self.repo, ".flag-hygiene", f"plan-{self.plan_id()}.json")))
        acts = {a["flag"]: a for a in plan["actions"]}
        self.assertEqual(acts["checkout_cta"]["conclude"]["winner"], "buy_now")
        self.assertEqual(acts["checkout_cta"]["serve"]["value"], "buy_now")
        self.assertNotIn("search_placeholder", acts)
        self.assertIn("no clear winner", next(k["why"] for k in plan["keep"] if k["flag"] == "search_placeholder"))

    def test_no_clear_winner_is_refused_never_picked(self):
        p = self.fh("plan", "--resolve", "search_placeholder=examples", check=4)
        self.assertIn("never picks", p.stdout)
        p = self.fh("plan", "--only", "search_placeholder", check=0)
        self.assertIn("archive 0 flag(s)", p.stdout)
        self.assertEqual(self.mock.state.writes, [])

    def test_threshold_positive_control(self):
        # 96% passes the 95% rule ...
        self.seed_with(search_placeholder=({"examples": {"chance": 0.96, "lift": 0.1, "n": 500},
                                            "control": {"n": 510}}, None))
        rows = self.scan_rows()
        self.assertIn("examples wins 96.0%", rows["search_placeholder"]["why"])

    def test_threshold_negative_control(self):
        # ... 94% does not; too few users and a broken split don't either
        self.seed_with(search_placeholder=({"examples": {"chance": 0.94, "lift": 0.1, "n": 500},
                                            "control": {"n": 510}}, None),
                       checkout_cta=({"buy_now": {"chance": 0.99, "lift": 0.4, "n": 40}, "control": {"n": 38}}, None))
        rows = self.scan_rows()
        self.assertIn("no clear winner", rows["search_placeholder"]["why"])
        self.assertIn("not enough users", rows["checkout_cta"]["why"])
        self.seed_with(checkout_cta=({"buy_now": {"chance": 0.99, "lift": 0.4, "n": 900}, "control": {"n": 600}}, 0.0001))
        self.assertIn("sample ratio mismatch", self.scan_rows()["checkout_cta"]["why"])

    def test_result_change_after_plan_refused(self):
        pid = self._plan()
        self.assertEqual(self.approve_via_tty(pid)[0], 0)
        self.fh("code", pid)
        self.fh("verify", pid, "--prune", check=0)
        x = next(x for x in self.mock.state.experiments if x["name"] == "Checkout button copy")
        x["results"]["buy_now"]["chance"] = 0.80
        p = self.fh("apply", pid, check=4)
        self.assertIn("result changed", p.stdout)
        self.assertEqual(self.mock.state.writes, [])


class TestDecideUnit(unittest.TestCase):
    def exp(self, inf, n, srm=None):
        return {"options": [{"k": "b", "v": "b", "id": 1}],
                "result": {"srm": srm, "m": {"inf": inf, "lift": {k: 0 for k in inf}, "n": n}}}

    def test_rules(self):
        self.assertEqual(core.decide_winner(self.exp({"b": 0.97}, {"b": 200, "control": 200}))["winner"], "b")
        self.assertEqual(core.decide_winner(self.exp({"b": 0.03}, {"b": 200, "control": 200}))["winner"], "control")
        self.assertIsNone(core.decide_winner(self.exp({"b": 0.5}, {"b": 200, "control": 200}))["winner"])
        self.assertIsNone(core.decide_winner(self.exp({"b": 0.99}, {"b": 99, "control": 200}))["winner"])
        self.assertIsNone(core.decide_winner(self.exp({"b": 0.99}, {"b": 200, "control": 200}, srm=0.001))["winner"])
        self.assertIsNone(core.decide_winner({"options": [], "result": None})["winner"])

    def test_write_guard(self):
        from fhlib import cli
        self.assertTrue(cli.is_write(["api", "x/", "-F", "a=1"]))
        self.assertTrue(cli.is_write(["api", "x/", "-X", "DELETE"]))
        self.assertFalse(cli.is_write(["api", "x/"]))
        with self.assertRaises(PermissionError):
            cli.run(["api", "api/v1/environments/x/experiments/1/complete/", "-F", "rollout_decision=control"])


class TestCodemod(unittest.TestCase):
    def test_js_experiment_ternary_and_if(self):
        src = ("const l = flags.getExperimentFlag('cta', u.id).value === 'buy_now' ? 'Buy now' : 'Checkout';\n"
               "if (flags.getExperimentFlag('cta', u.id).value !== 'buy_now') {\n  old();\n}\nnext();\n")
        out, _ = codemod.transform("x.js", src, "cta", True, "buy_now")
        self.assertEqual(out, "const l = 'Buy now';\nnext();\n")
        out, _ = codemod.transform("x.js", src, "cta", True, "control")
        self.assertEqual(out, "const l = 'Checkout';\nold();\nnext();\n")

    def test_py_experiment_compare(self):
        src = ("def label(c, u):\n    if c.get_experiment_flag(\"cta\", identifier=u).value == \"buy_now\":\n"
               "        return \"Buy now\"\n    return \"Checkout\"\n")
        out, _ = codemod.transform("x.py", src, "cta", True, "buy_now")
        self.assertEqual(out, "def label(c, u):\n    return \"Buy now\"\n")
        out, _ = codemod.transform("x.py", src, "cta", True, "control")
        self.assertEqual(out, "def label(c, u):\n    return \"Checkout\"\n")

    def test_js_if_else_keeps_on_branch(self):
        src = "function f(flags) {\n  if (flags.isFeatureEnabled('a')) {\n    return 1;\n  } else {\n    return 2;\n  }\n}\n"
        out, _ = codemod.transform("x.js", src, "a", True, None)
        self.assertEqual(out, "function f(flags) {\n  return 1;\n}\n")
        out, _ = codemod.transform("x.js", src, "a", False, None)
        self.assertEqual(out, "function f(flags) {\n  return 2;\n}\n")

    def test_js_negated_and_no_else(self):
        src = "if (!flags.isFeatureEnabled('a')) {\n  legacy();\n}\nrun();\n"
        out, _ = codemod.transform("x.ts", src, "a", True, None)
        self.assertEqual(out, "run();\n")

    def test_js_compound_condition_simplified(self):
        src = "if (flags.isFeatureEnabled('a') && user.beta) {\n  x();\n}\n"
        out, _ = codemod.transform("x.js", src, "a", True, None)
        self.assertEqual(out, "if (user.beta) {\n  x();\n}\n")

    def test_js_else_if_chain(self):
        src = "if (flags.isFeatureEnabled('a')) {\n  a();\n} else if (b) {\n  b();\n}\n"
        out, _ = codemod.transform("x.js", src, "a", False, None)
        self.assertEqual(out, "if (b) {\n  b();\n}\n")

    def test_js_ternary_and_value(self):
        src = "const t = flags.isFeatureEnabled('a') ? 'x' : 'y';\nconst n = flags.getFeatureValue('a') ?? 3;\n"
        out, _ = codemod.transform("x.js", src, "a", False, 7)
        self.assertEqual(out, "const t = 'y';\nconst n = 7;\n")

    def test_js_strings_with_braces_untouched(self):
        src = "if (flags.isFeatureEnabled('a')) {\n  log('}{');\n}\n"
        out, _ = codemod.transform("x.js", src, "a", True, None)
        self.assertEqual(out, "log('}{');\n")

    def test_other_flags_untouched(self):
        src = "if (flags.isFeatureEnabled('ab')) {\n  x();\n}\n"
        out, notes = codemod.transform("x.js", src, "a", True, None)
        self.assertEqual(out, src)

    def test_python_if_elif(self):
        src = "def f(flags):\n    if flags.is_feature_enabled(\"a\"):\n        return 1\n    elif x:\n        return 2\n    return 3\n"
        out, _ = codemod.transform("x.py", src, "a", False, None)
        self.assertEqual(out, "def f(flags):\n    if x:\n        return 2\n    return 3\n")

    def test_python_removal_keeps_block_valid(self):
        src = "def f(flags):\n    if flags.is_feature_enabled('a'):\n        go()\n"
        out, _ = codemod.transform("x.py", src, "a", False, None)
        compile(out, "x.py", "exec")
        self.assertIn("pass", out)

    def test_python_ifexp_and_value(self):
        src = "m = 'a' if not flags.is_feature_enabled('f') else 'b'\nv = flags.get_feature_value('f')\n"
        out, _ = codemod.transform("x.py", src, "f", True, "hi")
        self.assertEqual(out, "m = 'b'\nv = 'hi'\n")

    def test_ci_gate(self):
        out, _ = codemod.transform("d.yml", "- run: flagsmith eval a --test && ./go.sh\n", "a", True, None)
        self.assertEqual(out, "- run: ./go.sh\n")


class TestClassifyUnit(unittest.TestCase):
    def inv(self, states, updated="2026-01-01T00:00:00Z", permanent=False):
        envs = [{"n": n, "k": n, "id": i} for i, n in enumerate(states)]
        f = {"id": 1, "name": "f", "permanent": permanent, "mv": 0, "created": updated,
             "envs": {n: {"enabled": s[0], "value": s[1], "so": 0, "io": 0, "updated": updated} for n, s in states.items()}}
        return {"envs": envs, "features": {"f": f}}

    def test_missing_data_means_keep(self):
        inv = self.inv({"Dev": (True, None), "Prod": (True, None)})
        del inv["features"]["f"]["envs"]["Prod"]
        rows = core.classify(inv, {"refs": {"f": ["a.js:1"]}, "called": {}, "dynamic": []}, core.parse_age("1d"))
        self.assertEqual(rows[0]["verdict"], "KEEP")

    def test_value_drift_detected(self):
        inv = self.inv({"Dev": (True, 1), "Prod": (True, 2)})
        rows = core.classify(inv, {"refs": {"f": ["a.js:1"]}, "called": {}, "dynamic": []}, core.parse_age("1d"))
        self.assertEqual(rows[0]["verdict"], "DRIFT")

    def test_policy_allows_difference(self):
        inv = self.inv({"Dev": (True, 1), "Prod": (True, 2)})
        rows = core.classify(inv, {"refs": {"f": ["a.js:1"]}, "called": {}, "dynamic": []}, core.parse_age("1d"),
                             expect_differs={"f"})
        self.assertEqual(rows[0]["verdict"], "KEEP")


if __name__ == "__main__":
    unittest.main()


class TestSpec(unittest.TestCase):
    """SKILL.md follows https://agentskills.io/specification."""

    def test_frontmatter(self):
        import re
        text = open(os.path.join(SKILL, "SKILL.md")).read()
        m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
        self.assertTrue(m)
        fm, body = m.group(1), m.group(2)
        name = re.search(r"^name: (.+)$", fm, re.M).group(1).strip()
        desc = re.search(r"^description: (.+)$", fm, re.M).group(1).strip()
        self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertLessEqual(len(name), 64)
        self.assertEqual(name, os.path.basename(SKILL))
        self.assertTrue(0 < len(desc) <= 1024)
        compat = re.search(r"^compatibility: (.+)$", fm, re.M)
        self.assertTrue(compat is None or len(compat.group(1)) <= 500)
        self.assertLess(len(body.splitlines()), 500)
        for ref in re.findall(r"\]\((references/[^)]+)\)", body):
            self.assertTrue(os.path.exists(os.path.join(SKILL, ref)), ref)


class TestUnreachable(unittest.TestCase):
    def test_js_code_after_inlined_return_removed(self):
        src = "function r(flags) {\n  if (flags.isFeatureEnabled('a')) {\n    return 2;\n  }\n  return 1;\n}\n"
        out, notes = codemod.transform("x.js", src, "a", True, None)
        self.assertEqual(out, "function r(flags) {\n  return 2;\n}\n")
        out, _ = codemod.transform("x.js", src, "a", False, None)
        self.assertEqual(out, "function r(flags) {\n  return 1;\n}\n")

    def test_py_code_after_inlined_return_removed(self):
        src = "def r(flags):\n    if flags.is_feature_enabled('a'):\n        return 2\n    x = 1\n    return x\n\n\ndef s():\n    pass\n"
        out, _ = codemod.transform("x.py", src, "a", True, None)
        self.assertEqual(out, "def r(flags):\n    return 2\n\n\ndef s():\n    pass\n")
