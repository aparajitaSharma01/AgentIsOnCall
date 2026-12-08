"""agentisoncall <command> -- see `agentisoncall -h`."""
import argparse
import json
import sys
from pathlib import Path

from .config import settings


def cmd_synth(a):
    from .telemetry.synthetic import all_scenarios, generate
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for f, s in all_scenarios():
        for seed in range(a.per_scenario):
            snap = generate(f, s, seed)
            (out / f"{snap['incident_id']}.json").write_text(json.dumps(snap))
            n += 1
    print(f"wrote {n} synthetic snapshots to {out}")


def cmd_inject(a):
    from .faults import injector
    label = injector.inject(a.fault, a.service, seed=a.seed)
    Path(a.label_out).write_text(json.dumps(label))
    print(json.dumps(label, indent=1))


def cmd_revert(a):
    from .faults import injector
    injector.revert(json.loads(Path(a.label).read_text()))
    print("reverted")


def cmd_capture(a):
    from .telemetry.capture import capture, save
    label = json.loads(Path(a.label).read_text()) if a.label else None
    p = save(capture(a.incident_id, label=label), settings.snapshots_dir)
    print(f"saved {p}")


def cmd_campaign(a):
    from .faults import campaign
    campaign.run(a.n, seed=a.seed)


def cmd_split(a):
    from .eval.splits import make_splits
    sp = make_splits(Path(a.snapshots))
    Path(a.out).write_text(json.dumps(sp, indent=1))
    c = {}
    for m in sp.values():
        k = f"{m['split']}/{m['variant']}"
        c[k] = c.get(k, 0) + 1
    print(json.dumps(c))


def _print_final(res):
    fin = res.get("final")
    if not fin:
        print(f"\nNo diagnosis ({res.get('stop_reason')}).")
        return
    print("\n=== DIAGNOSIS ===\n" + fin.get("summary", ""))
    for i, rc in enumerate(fin.get("root_causes", []), 1):
        print(f"\n{i}. {rc.get('service')} / {rc.get('category')} (confidence {rc.get('confidence')})\n   {rc.get('explanation', '')}")
        for e in rc.get("evidence", []):
            print(f"   - [{e.get('obs')}] {e.get('quote')}")
    if fin.get("recommended_actions"):
        print("\nRecommended actions:\n" + "\n".join(f" - {x}" for x in fin["recommended_actions"]))


def cmd_investigate(a):
    from .agent.loop import Investigation
    from .models import get_model
    from .rag.store import get_store
    from .safety.audit import AuditLog
    from .tools.registry import ToolRegistry
    if a.live:
        from .telemetry.live import LiveBackend
        backend = LiveBackend()
    else:
        from .telemetry.base import SnapshotBackend
        backend = SnapshotBackend.load(a.snapshot)
    reg = ToolRegistry(backend, kb=get_store(settings), max_chars=settings.max_obs_chars)
    inv = Investigation(get_model(a.model), reg, audit=AuditLog(settings.audit_path, settings.database_url),
                        max_steps=settings.max_steps, max_seconds=settings.max_seconds)
    res = inv.run(backend.alert())
    if a.verbose:
        for m in res["messages"]:
            print(f"\n--- {m['role']} ---\n{m['content'][:2500]}")
    _print_final(res)
    if not a.live and getattr(backend, "snap", {}).get("label"):
        from .eval.score import score
        print("\nscore vs ground truth:", json.dumps(score(res, backend.snap["label"])))
    from .agent.outcome import human_summary
    oc = res.get("outcome", {})
    print(f"\nOutcome: {oc.get('outcome')} ({oc.get('reason')})")
    if oc.get("outcome") != "diagnosed":
        print("Handing off to a human:\n" + human_summary(res))
    elif a.remediate:
        _remediate(a, res, backend, inv.id)
    while a.chat:
        try:
            q = input("\nengineer> ").strip()
        except EOFError:
            break
        if not q or q in ("exit", "quit"):
            break
        print(inv.followup(q))


def _remediate(a, res, backend, iid):
    from .remediation.executor import Executor
    from .remediation.policy import UnsafeFix, propose
    from .safety.audit import AuditLog
    if not a.live:
        print("Remediation needs --live (it changes the cluster).")
        return
    try:
        fix = propose(res["final"], res["outcome"])
    except UnsafeFix as e:
        print(f"Proposed fix rejected by the allow-list: {e}")
        return
    if not fix:
        print("No safe fix available for this diagnosis; handing off to a human.")
        return
    print(f"\nProposed fix: {fix.describe()}  ({fix.reason})")

    def approve(f):
        if a.yes:
            print("Auto-approved (--yes).")
            return True
        return input("Apply this fix? [y/N] ").strip().lower() == "y"

    def probes():
        backend.refresh()
        return backend.probes()
    ex = Executor(probe_fn=probes, audit=AuditLog(settings.audit_path, settings.database_url), investigation_id=iid)
    print("Applying, then watching the user probes (up to 4 min)...")
    rec = ex.run(fix, approve)
    msg = {"recovered": f"Recovered in {rec.get('recovery_s')} s.", "rolled_back": "Probes did not recover; fix was undone automatically.",
           "declined": "Fix declined; nothing was changed."}[rec["result"]]
    print(msg)


def cmd_console(a):
    import webbrowser
    import uvicorn
    from .api import server
    if a.watch:
        server._console.start_watch(a.model)
    url = f"http://localhost:{a.port}/console"
    print(f"Incident console: {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(url)
    uvicorn.run(server.app, host="127.0.0.1", port=a.port, log_level="warning")


def cmd_watch(a):
    from .remediation.watch import watch
    try:
        watch(a.model, approve_mode=a.approve, interval=a.interval)
    except KeyboardInterrupt:
        print("\nStopped watching.")


def cmd_fix_eval(a):
    from .remediation import fixeval
    print(json.dumps(fixeval.run(a.n, model_name=a.model, approve_all=a.yes, seed=a.seed), indent=1))


def cmd_eval(a):
    from .eval.report import build_report
    from .eval.runner import run_many
    from .eval.splits import load_split
    files = load_split(Path(a.snapshots), Path(a.splits), a.split)
    if a.limit:
        files = files[: a.limit]
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    trajs = []
    for setup in a.setups.split(","):
        p = out_dir / f"{setup}.jsonl"
        run_many(files, setup, settings, p, workers=a.workers, use_kb=not a.no_kb)
        trajs.append(p)
    rows = build_report(trajs, out_dir / "report.md", out_dir / "results.json")
    print((out_dir / "report.md").read_text())
    return rows


def cmd_collect(a):
    from .eval.runner import run_many
    from .eval.splits import load_split
    files = load_split(Path(a.snapshots), Path(a.splits), "train")
    run_many(files, a.setup, settings, Path(a.out), workers=a.workers, samples=a.samples,
             temperature=a.temperature if a.samples > 1 else 0.0)


def cmd_export_sft(a):
    from .trajectories.export_sft import export
    print(json.dumps(export([Path(p) for p in a.trajectories], Path(a.out)), indent=1))


def cmd_report(a):
    from .eval.report import build_report
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    build_report([Path(p) for p in a.trajectories], out / "report.md", out / "results.json")
    print((out / "report.md").read_text())


def cmd_kb_index(a):
    from .rag.store import PgVectorStore, load_chunks
    chunks = load_chunks(settings.kb_dir)
    if not settings.database_url:
        print(f"{len(chunks)} chunks; DATABASE_URL not set, BM25 store will be used at query time.")
        return
    print(f"indexed {PgVectorStore(settings.database_url, kb_dir=settings.kb_dir).index(chunks)} chunks into pgvector")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agentisoncall")
    sub = p.add_subparsers(dest="cmd", required=True)
    snaps = str(settings.snapshots_dir)
    splits = str(settings.data_dir / "splits.json")

    s = sub.add_parser("synth", help="write synthetic snapshots (offline development only)")
    s.add_argument("--out", default=str(settings.data_dir / "synthetic"))
    s.add_argument("--per-scenario", type=int, default=3)
    s.set_defaults(fn=cmd_synth)

    s = sub.add_parser("inject", help="inject one fault on the testbed")
    s.add_argument("fault"); s.add_argument("service")
    s.add_argument("--seed", type=int, default=0); s.add_argument("--label-out", default="label.json")
    s.set_defaults(fn=cmd_inject)

    s = sub.add_parser("revert", help="revert a fault from its label file")
    s.add_argument("--label", default="label.json"); s.set_defaults(fn=cmd_revert)

    s = sub.add_parser("capture", help="capture a snapshot of the live cluster")
    s.add_argument("incident_id"); s.add_argument("--label"); s.set_defaults(fn=cmd_capture)

    s = sub.add_parser("campaign", help="automatically generate N labeled incidents")
    s.add_argument("--n", type=int, default=50); s.add_argument("--seed", type=int, default=0)
    s.set_defaults(fn=cmd_campaign)

    s = sub.add_parser("split", help="create train/test split (held-out fault variants)")
    s.add_argument("--snapshots", default=snaps); s.add_argument("--out", default=splits)
    s.set_defaults(fn=cmd_split)

    s = sub.add_parser("investigate", help="run the agent on a snapshot or the live cluster")
    s.add_argument("--snapshot"); s.add_argument("--live", action="store_true")
    s.add_argument("--model", default="large", help="large | small | small-ft | rules | anthropic:<id> | openai:<id>")
    s.add_argument("--chat", action="store_true", help="ask follow-up questions afterwards")
    s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument("--remediate", action="store_true", help="propose a fix and apply it after approval (needs --live)")
    s.add_argument("--yes", action="store_true", help="auto-approve the fix (testing only)")
    s.set_defaults(fn=cmd_investigate)

    s = sub.add_parser("console", help="open the incident console in the browser")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--watch", action="store_true", help="start watching the live cluster right away")
    s.add_argument("--model", default="large")
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_console)

    s = sub.add_parser("watch", help="always-on: detect alerts, investigate, fix with engineer approval")
    s.add_argument("--model", default="large")
    s.add_argument("--approve", default="prompt", choices=["prompt", "auto", "never"])
    s.add_argument("--interval", type=int, default=15)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("fix-eval", help="inject faults and measure diagnosis -> approved fix -> recovery")
    s.add_argument("--n", type=int, default=10); s.add_argument("--model", default="large")
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--yes", action="store_true", help="auto-approve every fix (state this in results)")
    s.set_defaults(fn=cmd_fix_eval)

    s = sub.add_parser("collect", help="collect training trajectories on the train split")
    s.add_argument("--snapshots", default=snaps); s.add_argument("--splits", default=splits)
    s.add_argument("--setup", default="agent-large")
    s.add_argument("--samples", type=int, default=1, help=">1 samples per incident at --temperature")
    s.add_argument("--temperature", type=float, default=0.7)
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--out", default=str(settings.trajectories_dir / "train_agent-large.jsonl"))
    s.set_defaults(fn=cmd_collect)

    s = sub.add_parser("export-sft", help="filter trajectories into SFT data")
    s.add_argument("trajectories", nargs="+"); s.add_argument("--out", default=str(settings.data_dir / "sft" / "train.jsonl"))
    s.set_defaults(fn=cmd_export_sft)

    s = sub.add_parser("eval", help="run setups on a split and write the report")
    s.add_argument("--snapshots", default=snaps); s.add_argument("--splits", default=splits)
    s.add_argument("--split", default="test")
    s.add_argument("--setups", default="baseline,agent-large,agent-small,agent-small-ft")
    s.add_argument("--workers", type=int, default=4); s.add_argument("--limit", type=int, default=0)
    s.add_argument("--no-kb", action="store_true", help="ablation: disable the knowledge-base tool")
    s.add_argument("--out", default=str(settings.data_dir / "eval"))
    s.set_defaults(fn=cmd_eval)

    s = sub.add_parser("report", help="rebuild the report from trajectory files")
    s.add_argument("trajectories", nargs="+"); s.add_argument("--out", default=str(settings.data_dir / "eval"))
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("kb-index", help="embed the knowledge base into pgvector")
    s.set_defaults(fn=cmd_kb_index)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
