"""Turn synthetic-probe results into the alert that triggers an investigation.

The prober (testbed/prober) exercises user journeys on the frontend. An alert
fires when an endpoint's recent error rate or latency crosses a threshold,
which is how real SLO-based paging works: we page on user-visible symptoms,
not on causes.
"""

ERROR_RATE_THRESHOLD = 0.5
LATENCY_MS_THRESHOLD = 1500.0
LOOKBACK_S = 120


def _p95(xs):
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]


def detect(probes: dict, now: float):
    """Return an alert dict, or None if every endpoint looks healthy."""
    worst = None
    for endpoint, series in probes.items():
        recent = [p for p in series if p[0] >= now - LOOKBACK_S]
        if not recent:
            continue
        err = 1 - sum(p[1] for p in recent) / len(recent)
        p95 = _p95([p[2] for p in recent])
        score = None
        if err >= ERROR_RATE_THRESHOLD:
            score = (2, err)
            desc = (f"{err:.0%} of synthetic requests to {endpoint} failed in the last "
                    f"{LOOKBACK_S // 60} minutes (threshold {ERROR_RATE_THRESHOLD:.0%}).")
            title = f"High error rate on {endpoint}"
        elif p95 >= LATENCY_MS_THRESHOLD:
            score = (1, p95)
            desc = (f"p95 latency of synthetic requests to {endpoint} is {p95:.0f} ms over the last "
                    f"{LOOKBACK_S // 60} minutes (threshold {LATENCY_MS_THRESHOLD:.0f} ms).")
            title = f"High latency on {endpoint}"
        if score and (worst is None or score > worst[0]):
            bad = [p[0] for p in series if p[1] == 0 or p[2] >= LATENCY_MS_THRESHOLD]
            started = min(bad) if bad else now - LOOKBACK_S
            worst = (score, {"title": title, "description": desc,
                             "endpoint": endpoint, "started_at": started})
    return worst[1] if worst else None
