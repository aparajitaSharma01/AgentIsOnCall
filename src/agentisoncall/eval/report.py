"""Aggregate scored trajectories into the results table for the paper."""
import json
import random
import statistics
from collections import defaultdict

from ..agent.outcome import classify
from ..taxonomy import CATEGORIES
from ..trajectories.store import read

ORDER = ["baseline", "agent-large", "agent-small", "agent-small-ft", "agent-rules"]


def bootstrap_ci(xs, n=2000, seed=0):
    if not xs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(xs) for _ in xs) / len(xs) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def aggregate(records):
    by = defaultdict(list)
    for r in records:
        if r.get("score") and r.get("sample", 0) == 0:
            by[r["setup"]].append(r)
    rows = {}
    for setup, rs in by.items():
        sc = [r["score"] for r in rs]
        top1 = [float(s["top1"]) for s in sc]
        lo, hi = bootstrap_ci(top1)
        rows[setup] = {
            "n": len(sc), "top1": statistics.fmean(top1), "top1_ci": [lo, hi],
            "top3": statistics.fmean(float(s["top3"]) for s in sc),
            "service_top1": statistics.fmean(float(s["service_top1"]) for s in sc),
            "grounded": statistics.fmean(float(s["grounded"]) for s in sc),
            "evidence_valid": statistics.fmean(s["evidence_valid_rate"] for s in sc),
            "steps": statistics.fmean(s["steps"] for s in sc),
            "median_time_s": statistics.median(s["wall_time_s"] for s in sc),
            "tokens": statistics.fmean(s["input_tokens"] + s["output_tokens"] for s in sc),
            "no_answer": statistics.fmean(float(not s["answered"]) for s in sc),
            "outcomes": {k: sum(1 for r in rs if (r.get("outcome") or classify(r))["outcome"] == k)
                         for k in ("diagnosed", "needs_review", "escalated")},
            "by_category": {c: _rate([r for r in rs if r["label"]["category"] == c]) for c in CATEGORIES},
            "by_variant": {v: _rate([r for r in rs if r.get("variant") == v]) for v in ("seen", "unseen")},
        }
    return rows


def _rate(rs):
    return {"n": len(rs), "top1": statistics.fmean(float(r["score"]["top1"]) for r in rs) if rs else None}


def paired_wins(records, a, b):
    """Incidents where setup a is right and b wrong, and vice versa (for a McNemar-style comparison)."""
    pa = {r["incident_id"]: r["score"]["top1"] for r in records if r["setup"] == a and r.get("sample", 0) == 0}
    pb = {r["incident_id"]: r["score"]["top1"] for r in records if r["setup"] == b and r.get("sample", 0) == 0}
    common = pa.keys() & pb.keys()
    return {"n": len(common), f"{a}_only": sum(pa[i] and not pb[i] for i in common),
            f"{b}_only": sum(pb[i] and not pa[i] for i in common)}


def render(rows, records) -> str:
    pct = lambda x: "-" if x is None else f"{100 * x:.0f}%"
    setups = [s for s in ORDER if s in rows] + [s for s in rows if s not in ORDER]
    out = ["# AgentIsOnCall evaluation results", "",
           "| Setup | n | Top-1 (95% CI) | Top-3 | Service top-1 | Grounded | Evidence valid | Steps | Median time | Tokens | No answer |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in setups:
        r = rows[s]
        out.append(f"| {s} | {r['n']} | {pct(r['top1'])} ({pct(r['top1_ci'][0])}-{pct(r['top1_ci'][1])}) | {pct(r['top3'])} | "
                   f"{pct(r['service_top1'])} | {pct(r['grounded'])} | {pct(r['evidence_valid'])} | {r['steps']:.1f} | "
                   f"{r['median_time_s']:.1f}s | {r['tokens']:.0f} | {pct(r['no_answer'])} |")
    out += ["", "## Outcomes (diagnosed / needs human review / escalated)", ""]
    for s in setups:
        o = rows[s]["outcomes"]
        out.append(f"- {s}: {o['diagnosed']} / {o['needs_review']} / {o['escalated']}")
    out += ["", "## Top-1 accuracy by fault category", "", "| Category | " + " | ".join(setups) + " |",
            "|---|" + "---|" * len(setups)]
    for c in CATEGORIES:
        out.append(f"| {c} | " + " | ".join(f"{pct(rows[s]['by_category'][c]['top1'])} (n={rows[s]['by_category'][c]['n']})"
                                             for s in setups) + " |")
    out += ["", "## Seen vs unseen fault variants (top-1)", "", "| Variant | " + " | ".join(setups) + " |",
            "|---|" + "---|" * len(setups)]
    for v in ("seen", "unseen"):
        out.append(f"| {v} | " + " | ".join(f"{pct(rows[s]['by_variant'][v]['top1'])} (n={rows[s]['by_variant'][v]['n']})"
                                             for s in setups) + " |")
    pairs = [("agent-small-ft", "agent-large"), ("agent-small-ft", "agent-small"), ("agent-large", "baseline")]
    pw = [(a, b, paired_wins(records, a, b)) for a, b in pairs if a in rows and b in rows]
    if pw:
        out += ["", "## Paired comparison (same incidents)", ""]
        for a, b, w in pw:
            out.append(f"- {a} vs {b}: n={w['n']}, only {a} correct: {w[a + '_only']}, only {b} correct: {w[b + '_only']}")
    return "\n".join(out) + "\n"


def build_report(traj_files, out_md, out_json):
    records = [r for f in traj_files for r in read(f)]
    rows = aggregate(records)
    out_md.write_text(render(rows, records))
    out_json.write_text(json.dumps(rows, indent=1))
    return rows
