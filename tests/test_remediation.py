import json
import unittest

from helpers import ScriptedModel  # noqa: F401  (sets sys.path)

from agentisoncall.agent.outcome import classify, human_summary
from agentisoncall.remediation.executor import Executor, probes_healthy
from agentisoncall.remediation.policy import Fix, UnsafeFix, propose, validate


def result(final, obs=None, stop="final"):
    return {"final": final, "observations": obs or {}, "stop_reason": stop, "tool_calls": []}


GOOD = {"root_causes": [{"service": "paymentservice", "category": "no_capacity", "confidence": 0.85,
                         "evidence": [{"obs": "obs-1", "quote": "pods: no pods exist"}]}]}
OBS = {"obs-1": "paymentservice ready 0/0 pods: no pods exist"}


class TestOutcome(unittest.TestCase):
    def test_three_outcomes(self):
        self.assertEqual(classify(result(GOOD, OBS))["outcome"], "diagnosed")
        fake = json.loads(json.dumps(GOOD)); fake["root_causes"][0]["evidence"][0]["quote"] = "made up line here"
        self.assertEqual(classify(result(fake, OBS))["outcome"], "needs_review")
        low = json.loads(json.dumps(GOOD)); low["root_causes"][0]["confidence"] = 0.2
        self.assertEqual(classify(result(low, OBS))["outcome"], "needs_review")
        self.assertEqual(classify(result(None, stop="budget_exhausted"))["outcome"], "escalated")
        self.assertIn("escalated", human_summary(result(None, stop="budget_exhausted")))


class TestPolicy(unittest.TestCase):
    def test_default_fixes(self):
        f = propose(GOOD, {"outcome": "diagnosed"})
        self.assertEqual((f.action, f.service, f.replicas), ("scale", "paymentservice", 1))
        bad = {"root_causes": [{"service": "cartservice", "category": "bad_image"}]}
        self.assertEqual(propose(bad, {"outcome": "diagnosed"}).action, "rollback")
        self.assertIsNone(propose(GOOD, {"outcome": "needs_review"}))

    def test_allow_list(self):
        with self.assertRaises(UnsafeFix):
            validate(Fix("delete", "cartservice"))
        with self.assertRaises(UnsafeFix):
            validate(Fix("scale", "cartservice", 50))
        with self.assertRaises(UnsafeFix):
            validate(Fix("rollback", "mysql"))
        sug = dict(GOOD, fix={"action": "drop_database", "service": "paymentservice"})
        with self.assertRaises(UnsafeFix):
            propose(sug, {"outcome": "diagnosed"})


class FakeCluster:
    def __init__(self, recovers=True):
        self.calls, self.recovers, self.t = [], recovers, 1000.0

    def kubectl(self, *args):
        self.calls.append(args)
        if args[:2] == ("get", "deployment"):
            return json.dumps({"spec": {"replicas": 0, "template": {"spec": {"containers": [{"name": "server"}]}}}})
        return ""

    def probes(self):
        ok = 1 if self.recovers else 0
        return {ep: [[self.t - 30 * i, ok, 50.0] for i in range(6)] for ep in ("home", "checkout")}

    def sleep(self, s):
        self.t += s

    def clock(self):
        return self.t


class TestExecutor(unittest.TestCase):
    def run_fix(self, recovers, approve=True):
        c = FakeCluster(recovers)
        ex = Executor(kubectl=c.kubectl, probe_fn=c.probes, sleep=c.sleep, clock=c.clock, verify_timeout=120)
        rec = ex.run(Fix("scale", "paymentservice", 1), lambda f: approve)
        return rec, c

    def test_recovers(self):
        rec, c = self.run_fix(True)
        self.assertEqual(rec["result"], "recovered")
        self.assertIn(("scale", "deployment/paymentservice", "--replicas=1"), c.calls)

    def test_auto_undo(self):
        rec, c = self.run_fix(False)
        self.assertEqual(rec["result"], "rolled_back")
        self.assertEqual(c.calls[-1][0], "patch")

    def test_decline_changes_nothing(self):
        rec, c = self.run_fix(True, approve=False)
        self.assertEqual(rec["result"], "declined")
        self.assertEqual(c.calls, [])

    def test_probe_health(self):
        self.assertFalse(probes_healthy({"home": [[10, 1, 50]]}, since=0)[0])
        self.assertTrue(probes_healthy({"home": [[10, 1, 50], [20, 1, 60]]}, since=0)[0])
        self.assertFalse(probes_healthy({"home": [[10, 1, 50], [20, 0, 60]]}, since=0)[0])


if __name__ == "__main__":
    unittest.main()
