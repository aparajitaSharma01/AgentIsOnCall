import json
import tempfile
import unittest
from pathlib import Path

from helpers import ScriptedModel

from agentisoncall.agent.baseline import run_baseline
from agentisoncall.agent.loop import Investigation
from agentisoncall.agent.parse import ParseError, extract_json, parse_step
from agentisoncall.config import ROOT, Settings
from agentisoncall.eval.report import aggregate, render
from agentisoncall.eval.runner import run_one
from agentisoncall.eval.score import evidence_valid, score
from agentisoncall.eval.splits import make_splits
from agentisoncall.models.rules import RuleBasedModel
from agentisoncall.rag.store import BM25Store
from agentisoncall.safety.redact import redact
from agentisoncall.telemetry import alerting
from agentisoncall.telemetry.base import SnapshotBackend
from agentisoncall.telemetry.live import _ts, spec_diff
from agentisoncall.telemetry.synthetic import all_scenarios, generate
from agentisoncall.tools.registry import ToolError, ToolRegistry
from agentisoncall.trajectories import store
from agentisoncall.trajectories.export_sft import export

KB = BM25Store.from_dir(ROOT / "kb")


def reg_for(fault, svc, seed=0, max_chars=3000):
    snap = generate(fault, svc, seed)
    return snap, ToolRegistry(SnapshotBackend(snap), kb=KB, max_chars=max_chars)


class TestParse(unittest.TestCase):
    def test_fenced_and_prose(self):
        t = 'Sure!\n```json\n{"thought": "x", "action": "get_pods", "args": {"service": "frontend"}}\n```'
        s = parse_step(t)
        self.assertEqual(s["kind"], "action")
        self.assertEqual(s["args"]["service"], "frontend")

    def test_final_requires_root_causes(self):
        with self.assertRaises(ParseError):
            parse_step('{"final": {"summary": "x", "root_causes": []}}')

    def test_braces_inside_strings(self):
        self.assertEqual(extract_json('noise {"a": "}{"} tail')["a"], "}{")

    def test_answer_only_in_followup(self):
        with self.assertRaises(ParseError):
            parse_step('{"answer": "hi"}')
        self.assertEqual(parse_step('{"answer": "hi"}', followup=True)["kind"], "answer")


class TestTools(unittest.TestCase):
    def test_validation(self):
        _, reg = reg_for("no_capacity", "paymentservice")
        with self.assertRaises(ToolError):
            reg.call("get_pods", {"service": "nonexistent"})
        with self.assertRaises(ToolError):
            reg.call("rm_rf", {})
        with self.assertRaises(ToolError):
            reg.call("query_metric", {"service": "frontend", "metric": "disk"})
        text, args = reg.call("get_pods", {"service": "Payment_Service"})   # normalized
        self.assertEqual(args["service"], "paymentservice")
        self.assertIn("no pods exist", text)

    def test_truncation(self):
        _, reg = reg_for("config_error", "frontend", max_chars=300)
        text, _ = reg.call("search_logs", {"service": "frontend", "limit": 200})
        self.assertIn("truncated", text)

    def test_log_collapsing(self):
        _, reg = reg_for("no_capacity", "productcatalogservice")
        text, _ = reg.call("search_logs", {"service": "frontend", "level": "error"})
        self.assertRegex(text, r"x\d+ ")
        self.assertIn("productcatalogservice", text)

    def test_every_tool_runs_on_every_scenario(self):
        for f, s in all_scenarios():
            _, reg = reg_for(f, s)
            for name, args in [("cluster_overview", {}), ("probe_status", {}), ("recent_changes", {}),
                               ("get_events", {"service": s}), ("get_deployment", {"service": s}),
                               ("query_metric", {"service": s, "metric": "restarts"}),
                               ("service_dependencies", {"service": s}),
                               ("search_knowledge_base", {"query": "pods not ready"})]:
                reg.call(name, args)

    def test_redaction(self):
        out = redact('password=hunter2 Authorization: Bearer abcdefghijklmnop user a@b.com')
        self.assertNotIn("hunter2", out)
        self.assertNotIn("abcdefghijklmnop", out)
        self.assertNotIn("a@b.com", out)


class TestAgentLoop(unittest.TestCase):
    def test_rules_policy_end_to_end(self):
        for f in ["crash_on_start", "bad_image", "config_error", "memory_exhaustion",
                  "cpu_starvation", "no_capacity", "probe_misconfig"]:
            svc = "currencyservice" if f != "config_error" else "checkoutservice"
            snap, reg = reg_for(f, svc)
            res = Investigation(RuleBasedModel(), reg).run(SnapshotBackend(snap).alert())
            sc = score(res, snap["label"])
            self.assertTrue(sc["top1"], (f, res["final"]))
            self.assertTrue(sc["grounded"], f)

    def test_budget_forces_final(self):
        snap, reg = reg_for("no_capacity", "paymentservice")
        act = '{"thought": "t", "action": "get_events", "args": {"service": "frontend", "limit": %d}}'
        final = json.dumps({"thought": "done", "final": {"summary": "s", "root_causes": [
            {"service": "paymentservice", "category": "no_capacity", "evidence": []}]}})
        model = ScriptedModel([act % i for i in range(1, 5)] + [final])  # 4th action exceeds budget
        res = Investigation(model, reg, max_steps=3).run(snap["alert"])
        self.assertEqual(res["steps"], 3)
        self.assertEqual(res["stop_reason"], "forced_final")
        self.assertIn("budget exhausted", res["messages"][-2]["content"])

    def test_duplicate_calls_short_circuit(self):
        snap, reg = reg_for("bad_image", "frontend")
        act = '{"thought": "t", "action": "get_pods", "args": {"service": "frontend"}}'
        res = Investigation(ScriptedModel([act]), reg, max_steps=3).run(snap["alert"])
        self.assertIn("identical to obs-1", res["observations"]["obs-2"])
        self.assertEqual(res["stop_reason"], "budget_exhausted")

    def test_format_errors_are_capped(self):
        snap, reg = reg_for("bad_image", "frontend")
        res = Investigation(ScriptedModel(["I think it's DNS."]), reg).run(snap["alert"])
        self.assertEqual(res["stop_reason"], "format_errors")
        self.assertIsNone(res["final"])

    def test_tool_errors_reported_not_raised(self):
        snap, reg = reg_for("bad_image", "frontend")
        bad = '{"thought": "t", "action": "get_pods", "args": {"service": "mysql"}}'
        final = '{"final": {"summary": "s", "root_causes": [{"service": "frontend", "category": "bad_image"}]}}'
        res = Investigation(ScriptedModel([bad, final]), reg).run(snap["alert"])
        self.assertTrue(res["tool_calls"][0]["error"])
        self.assertIn("unknown service", res["observations"]["obs-1"])

    def test_followup_chat(self):
        snap, reg = reg_for("bad_image", "frontend")
        inv = Investigation(RuleBasedModel(), reg)
        inv.run(snap["alert"])
        inv.model = ScriptedModel(['{"thought": "t", "action": "get_deployment", "args": {"service": "frontend"}}',
                                   '{"thought": "t", "answer": "Roll back to v0.10.2 (obs-5)."}'])
        self.assertIn("Roll back", inv.followup("What should I roll back to?"))

    def test_baseline(self):
        snap, reg = reg_for("memory_exhaustion", "shippingservice")
        final = json.dumps({"thought": "t", "final": {"summary": "s", "root_causes": [{
            "service": "shippingservice", "category": "memory_exhaustion",
            "evidence": [{"obs": "obs-0", "quote": "last_termination=OOMKilled"}]}]}})
        res = run_baseline(ScriptedModel(["oops", final]), reg, snap["alert"])
        sc = score(res, snap["label"])
        self.assertTrue(sc["top1"] and sc["grounded"])


class TestScoring(unittest.TestCase):
    def test_fabricated_evidence_rejected(self):
        obs = {"obs-1": "pod x  phase=Running last_termination=OOMKilled"}
        self.assertTrue(evidence_valid({"obs": "obs-1", "quote": "last_termination=OOMKilled"}, obs))
        self.assertFalse(evidence_valid({"obs": "obs-1", "quote": "memory leak detected in heap"}, obs))
        self.assertFalse(evidence_valid({"obs": "obs-9", "quote": "last_termination=OOMKilled"}, obs))
        self.assertFalse(evidence_valid({"obs": "obs-1", "quote": "x"}, obs))

    def test_top3_and_aliases(self):
        res = {"final": {"root_causes": [{"service": "frontend", "category": "config_error"},
                                         {"service": "Redis_Cart", "category": "no-capacity"}]}, "observations": {}}
        sc = score(res, {"service": "redis-cart", "category": "no_capacity"})
        self.assertFalse(sc["top1"])
        self.assertTrue(sc["top3"])


class TestData(unittest.TestCase):
    def test_alert_detection(self):
        now = 1000.0
        probes = {"home": [[now - i * 15, 1, 50] for i in range(20)],
                  "checkout": [[now - i * 15, 0 if i < 6 else 1, 30] for i in range(20)]}
        a = alerting.detect(probes, now)
        self.assertEqual(a["endpoint"], "checkout")
        self.assertIsNone(alerting.detect({"home": probes["home"]}, now))

    def test_every_synthetic_scenario_alerts(self):
        for f, s in all_scenarios():
            self.assertNotEqual(generate(f, s, 0)["alert"]["title"], "Manual investigation", (f, s))

    def test_live_helpers(self):
        self.assertAlmostEqual(_ts("2026-11-28T10:00:00Z"), _ts("2026-11-28T10:00:00.000000123Z"), places=3)
        d = spec_diff({"image": "a:1", "env": {"X": "1", "Y": "2"}}, {"image": "a:2", "env": {"X": "1", "Y": "3"}})
        self.assertEqual(d, {"env.Y": ["2", "3"], "image": ["a:1", "a:2"]})

    def test_rag_finds_runbook(self):
        hits = KB.search("container OOMKilled restarts memory limit", k=2)
        self.assertIn("memory", hits[0]["source"])

    def test_splits_hold_out_variants(self):
        with tempfile.TemporaryDirectory() as d:
            for f, s in all_scenarios():
                snap = generate(f, s, 0)
                Path(d, snap["incident_id"] + ".json").write_text(json.dumps(snap))
            sp = make_splits(Path(d))
            unseen = {(json.loads(Path(d, i + ".json").read_text())["label"]["category"],
                       json.loads(Path(d, i + ".json").read_text())["label"]["service"]) for i, m in sp.items() if m["variant"] == "unseen"}
            train = {(json.loads(Path(d, i + ".json").read_text())["label"]["category"],
                      json.loads(Path(d, i + ".json").read_text())["label"]["service"]) for i, m in sp.items() if m["split"] == "train"}
            self.assertTrue(unseen)
            self.assertFalse(unseen & train)

    def test_runner_report_and_sft_export(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Settings()
            traj = Path(d, "t.jsonl")
            for i, (f, s) in enumerate(all_scenarios()[:12]):
                p = Path(d, f"{f}-{s}.json")
                p.write_text(json.dumps(generate(f, s, 1)))
                rec = run_one(p, "agent-rules", settings, kb=KB, meta={"split": "train", "variant": "seen"})
                store.append(traj, rec)
            rows = aggregate(store.read(traj))
            self.assertIn("agent-rules", render(rows, store.read(traj)))
            stats = export([traj], Path(d, "sft.jsonl"))
            self.assertGreater(stats["kept"], 0)
            ex = json.loads(Path(d, "sft.jsonl").read_text().splitlines()[0])
            roles = [m["role"] for m in ex["messages"]]
            self.assertEqual(roles[:2], ["system", "user"])
            self.assertEqual(roles[-1], "assistant")
            self.assertTrue(all(a != b for a, b in zip(roles[1:], roles[2:])))  # strictly alternating


if __name__ == "__main__":
    unittest.main()
