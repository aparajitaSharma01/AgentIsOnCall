"""Synthetic incident snapshots.

These exist so the whole pipeline (tools, agent loop, scoring, trajectory
export, eval report) can be developed and tested without a cluster. They are
*not* evaluation data: the research results must come from real incidents
captured on the Kubernetes testbed. The generator follows the same schema and
mimics the symptom propagation seen on Online Boutique, including deliberate
distractors (an unrelated rollout shortly before the incident, noisy warnings
on healthy services).
"""
import json
import random

from ..taxonomy import DEPENDENCIES

ADDR = {"productcatalogservice": 3550, "currencyservice": 7000, "cartservice": 7070,
        "recommendationservice": 8080, "shippingservice": 50051, "checkoutservice": 5050,
        "adservice": 9555, "emailservice": 5000, "paymentservice": 50051, "redis-cart": 6379}
ENV_NAME = {"productcatalogservice": "PRODUCT_CATALOG_SERVICE_ADDR", "currencyservice": "CURRENCY_SERVICE_ADDR",
            "cartservice": "CART_SERVICE_ADDR", "recommendationservice": "RECOMMENDATION_SERVICE_ADDR",
            "shippingservice": "SHIPPING_SERVICE_ADDR", "checkoutservice": "CHECKOUT_SERVICE_ADDR",
            "adservice": "AD_SERVICE_ADDR", "emailservice": "EMAIL_SERVICE_ADDR",
            "paymentservice": "PAYMENT_SERVICE_ADDR", "redis-cart": "REDIS_ADDR"}
ENDPOINTS = ["home", "product", "add_to_cart", "view_cart", "checkout"]
# User journeys that break when a service is down (adservice/emailservice degrade gracefully).
IMPACT = {
    "frontend": ENDPOINTS,
    "productcatalogservice": ENDPOINTS,
    "currencyservice": ENDPOINTS,
    "cartservice": ["home", "add_to_cart", "view_cart", "checkout"],
    "redis-cart": ["home", "add_to_cart", "view_cart", "checkout"],
    "checkoutservice": ["checkout"],
    "paymentservice": ["checkout"],
    "shippingservice": ["view_cart", "checkout"],
    "recommendationservice": ["product", "view_cart"],
}
SYMPTOMATIC = list(IMPACT)
CONFIGURABLE = ["frontend", "checkoutservice", "recommendationservice", "cartservice"]
FAULT_SERVICES = {
    "crash_on_start": [s for s in SYMPTOMATIC if s != "redis-cart"],
    "bad_image": SYMPTOMATIC,
    "config_error": CONFIGURABLE,
    "memory_exhaustion": SYMPTOMATIC,
    "cpu_starvation": ["frontend", "currencyservice", "productcatalogservice", "cartservice"],
    "no_capacity": SYMPTOMATIC,
    "probe_misconfig": [s for s in SYMPTOMATIC if s != "redis-cart"],
}
STEP = 30


def _callers(svc):
    return [c for c, deps in DEPENDENCIES.items() if svc in deps]


def _rand_id(rng, n=5):
    return "".join(rng.choice("bcdfghjklmnpqrstvwxz2456789") for _ in range(n))


def generate(fault: str, service: str, seed: int = 0, now: float = 1_790_000_000.0) -> dict:
    rng = random.Random(f"{fault}:{service}:{seed}")
    window = 15 * 60
    t0 = now - rng.randint(100, 200)          # fault start
    times = [now - window + i * STEP for i in range(window // STEP + 1)]
    services, rollouts = {}, []

    def env_for(s):
        return {ENV_NAME[d]: f"{d}:{ADDR[d]}" for d in DEPENDENCIES.get(s, [])} | {"PORT": str(ADDR.get(s, 8080))}

    for s in DEPENDENCIES:
        rs = _rand_id(rng, 9)
        mem_limit = rng.choice([128, 256, 512])
        base_mem = mem_limit * rng.uniform(0.25, 0.5)
        dep = {"replicas": 1, "ready_replicas": 1,
               "image": f"us-central1-docker.pkg.dev/google-samples/microservices-demo/{s}:v0.10.2"
               if s != "redis-cart" else "redis:alpine",
               "command": None, "env": env_for(s) if s != "redis-cart" else {},
               "resources": {"requests": {"cpu": "100m", "memory": f"{mem_limit // 2}Mi"},
                             "limits": {"cpu": "200m", "memory": f"{mem_limit}Mi"}},
               "readiness_probe": {"grpc": {"port": ADDR.get(s, 8080)}} if s not in ("frontend", "redis-cart")
               else ({"httpGet": {"path": "/_healthz", "port": 8080}} if s == "frontend" else {"tcpSocket": {"port": 6379}})}
        pod = f"{s}-{rs}-{_rand_id(rng)}"
        services[s] = {
            "pods": [{"name": pod, "phase": "Running", "ready": True, "restarts": 0, "state": "running",
                      "reason": "", "last_termination_reason": ""}],
            "events": [],
            "deployment": dep,
            "metrics": {
                "cpu": [[t, round(rng.uniform(0.005, 0.04), 4)] for t in times],
                "cpu_throttling": [[t, round(rng.uniform(0.0, 0.03), 3)] for t in times],
                "memory": [[t, round(base_mem * rng.uniform(0.95, 1.05), 1)] for t in times],
                "memory_limit_ratio": [[t, round(base_mem / mem_limit * rng.uniform(0.95, 1.05), 3)] for t in times],
                "restarts": [[t, 0] for t in times],
                "ready_replicas": [[t, 1] for t in times],
            },
            "logs": [{"time": t + rng.uniform(0, STEP), "pod": pod, "previous": False,
                      "line": _healthy_line(s, rng)} for t in times[::2]],
            "_pod": pod, "_mem_limit": mem_limit,
        }

    # ---- distractors -------------------------------------------------------
    others = [s for s in DEPENDENCIES if s != service]
    d1 = rng.choice(others)
    rollouts.append({"service": d1, "revision": 4, "time": now - rng.randint(2400, 3300),
                     "change_cause": "release v0.10.2", "diff": {"image": [
                         services[d1]["deployment"]["image"].replace("v0.10.2", "v0.10.1"),
                         services[d1]["deployment"]["image"]]}})
    if rng.random() < 0.6:
        d2 = rng.choice([s for s in others if s != "redis-cart"])
        services[d2]["deployment"]["env"]["LOG_LEVEL"] = "debug"
        rollouts.append({"service": d2, "revision": 5, "time": t0 - rng.randint(20, 240),
                         "change_cause": "enable debug logging", "diff": {"env.LOG_LEVEL": ["info", "debug"]}})
    noisy = rng.choice(others)
    for _ in range(rng.randint(2, 5)):
        services[noisy]["logs"].append({"time": now - rng.uniform(0, window), "pod": services[noisy]["_pod"],
                                        "previous": False, "line": _noise_line(noisy, rng)})

    # ---- the fault -----------------------------------------------------------
    R = services[service]
    rev = rng.randint(6, 12)
    new_pod = f"{service}-{_rand_id(rng, 9)}-{_rand_id(rng)}"
    down = True   # does the root service stop serving?
    slow = False

    def roll(diff, cause):
        rollouts.append({"service": service, "revision": rev, "time": t0, "change_cause": cause, "diff": diff})
        R["events"] += [_ev(t0, "Normal", "ScalingReplicaSet", f"Scaled up replica set {new_pod.rsplit('-', 1)[0]} to 1", service),
                        _ev(t0 + 1, "Normal", "Scheduled", f"Successfully assigned boutique/{new_pod} to kind-worker", new_pod)]

    if fault == "crash_on_start":
        roll({"command": [None, ["/app/server-v2"]]}, rng.choice(["deploy hotfix build", "release v0.10.3"]))
        restarts = rng.randint(3, 6)
        R["pods"] = [{"name": new_pod, "phase": "Running", "ready": False, "restarts": restarts, "state": "waiting",
                      "reason": "CrashLoopBackOff", "last_termination_reason": "StartError"}]
        R["events"] += [_ev(t0 + 5, "Warning", "Failed", 'Error: failed to create containerd task: failed to create shim task: '
                            'OCI runtime create failed: runc create failed: unable to start container process: exec: '
                            '"/app/server-v2": stat /app/server-v2: no such file or directory: unknown', new_pod, restarts + 1),
                        _ev(now - 20, "Warning", "BackOff", "Back-off restarting failed container server in pod " + new_pod, new_pod, restarts * 3)]
        _ramp(R["metrics"]["restarts"], t0, lambda i: min(restarts, i // 2))
        R["deployment"]["command"] = ["/app/server-v2"]
    elif fault == "bad_image":
        old = R["deployment"]["image"]
        bad = old.rsplit(":", 1)[0] + ":v0.10.3-rc1"
        roll({"image": [old, bad]}, "release v0.10.3-rc1")
        R["deployment"]["image"] = bad
        reason = rng.choice(["ImagePullBackOff", "ErrImagePull"])
        R["pods"] = [{"name": new_pod, "phase": "Pending", "ready": False, "restarts": 0, "state": "waiting",
                      "reason": reason, "last_termination_reason": ""}]
        R["events"] += [_ev(t0 + 3, "Warning", "Failed", f'Failed to pull image "{bad}": rpc error: code = NotFound desc = '
                            f'failed to pull and unpack image "{bad}": not found', new_pod, 4),
                        _ev(now - 15, "Normal", "BackOff", f'Back-off pulling image "{bad}"', new_pod, 9)]
        _cut(R["metrics"], t0, ["cpu", "memory", "memory_limit_ratio", "cpu_throttling"])
    elif fault == "config_error":
        dep = rng.choice([d for d in DEPENDENCIES[service] if d in IMPACT])
        key = ENV_NAME[dep]
        good = f"{dep}:{ADDR[dep]}"
        badv = f"{dep}:{ADDR[dep] + 1}"
        roll({f"env.{key}": [good, badv]}, rng.choice(["config update", "update service endpoints"]))
        R["deployment"]["env"][key] = badv
        R["pods"] = [{"name": new_pod, "phase": "Running", "ready": True, "restarts": 0, "state": "running",
                      "reason": "", "last_termination_reason": ""}]
        down = False
        for t in _every(t0, now, 12):
            R["logs"].append({"time": t, "pod": new_pod, "previous": False,
                              "line": _call_error(service, dep, f"dial tcp 10.96.{rng.randint(1, 250)}.{rng.randint(1, 250)}:{ADDR[dep] + 1}: connect: connection refused")})
        affected = set(IMPACT[dep]) & set(IMPACT.get(service, ENDPOINTS)) or set(IMPACT[dep])
        _probes_fail = affected
    elif fault == "memory_exhaustion":
        old = R["deployment"]["resources"]["limits"]["memory"]
        roll({"resources": [R["deployment"]["resources"], {"requests": {"cpu": "100m", "memory": "8Mi"},
                                                            "limits": {"cpu": "200m", "memory": "12Mi"}}]},
             "tune resource requests")
        R["deployment"]["resources"] = {"requests": {"cpu": "100m", "memory": "8Mi"}, "limits": {"cpu": "200m", "memory": "12Mi"}}
        restarts = rng.randint(3, 7)
        R["pods"] = [{"name": new_pod, "phase": "Running", "ready": False, "restarts": restarts,
                      "state": rng.choice(["waiting", "running"]), "reason": "CrashLoopBackOff",
                      "last_termination_reason": "OOMKilled"}]
        R["events"] += [_ev(now - 25, "Warning", "BackOff", "Back-off restarting failed container server in pod " + new_pod, new_pod, restarts * 2)]
        _ramp(R["metrics"]["restarts"], t0, lambda i: min(restarts, i // 2))
        _ramp(R["metrics"]["memory_limit_ratio"], t0, lambda i: round(rng.uniform(0.9, 1.0), 3))
        _ramp(R["metrics"]["memory"], t0, lambda i: round(12 * rng.uniform(0.85, 1.0), 1))
        R["logs"].append({"time": now - 30, "pod": new_pod, "previous": True, "line": _startup_line(service)})
        _ = old
    elif fault == "cpu_starvation":
        roll({"resources": [R["deployment"]["resources"], {"requests": {"cpu": "5m", "memory": R["deployment"]["resources"]["requests"]["memory"]},
                                                            "limits": {"cpu": "5m", "memory": R["deployment"]["resources"]["limits"]["memory"]}}]},
             "tune resource requests")
        R["deployment"]["resources"]["limits"]["cpu"] = "5m"
        R["deployment"]["resources"]["requests"]["cpu"] = "5m"
        R["pods"] = [{"name": new_pod, "phase": "Running", "ready": True, "restarts": 0, "state": "running",
                      "reason": "", "last_termination_reason": ""}]
        _ramp(R["metrics"]["cpu_throttling"], t0, lambda i: round(rng.uniform(0.85, 0.99), 3))
        _ramp(R["metrics"]["cpu"], t0, lambda i: 0.005)
        down, slow = False, True
    elif fault == "no_capacity":
        R["deployment"]["replicas"] = 0
        R["deployment"]["ready_replicas"] = 0
        R["pods"] = []
        rsname = R["_pod"].rsplit("-", 1)[0]
        R["events"] += [_ev(t0, "Normal", "ScalingReplicaSet", f"Scaled down replica set {rsname} to 0 from 1", service),
                        _ev(t0 + 1, "Normal", "Killing", "Stopping container server", R["_pod"])]
        _cut(R["metrics"], t0, ["cpu", "memory", "memory_limit_ratio", "cpu_throttling"])
    elif fault == "probe_misconfig":
        old = R["deployment"]["readiness_probe"]
        newp = {"tcpSocket": {"port": 9}, "periodSeconds": 5, "failureThreshold": 1}
        roll({"readiness_probe": [old, newp]}, rng.choice(["harden health checks", "config update"]))
        R["deployment"]["readiness_probe"] = newp
        R["pods"] = [{"name": new_pod, "phase": "Running", "ready": False, "restarts": 0, "state": "running",
                      "reason": "", "last_termination_reason": ""}]
        R["events"] += [_ev(now - 10, "Warning", "Unhealthy", f"Readiness probe failed: dial tcp 10.244.0.{rng.randint(5, 60)}:9: connect: connection refused", new_pod, 30)]
        R["logs"].append({"time": t0 + 4, "pod": new_pod, "previous": False, "line": _startup_line(service)})
    else:
        raise ValueError(fault)

    if down:
        _ramp(R["metrics"]["ready_replicas"], t0 + 30, lambda i: 0)
        R["deployment"]["ready_replicas"] = 0
        _probes_fail = set(IMPACT.get(service, []))
        if service == "redis-cart" and rng.random() < 0.5:
            # Cascade: cartservice's own health check depends on redis, so the
            # caller ALSO looks broken. The agent must not stop at the first red service.
            C = services["cartservice"]
            C["pods"][0].update({"ready": False})
            C["events"].append(_ev(now - 12, "Warning", "Unhealthy", "Readiness probe failed: service unhealthy (responded with \"NOT_SERVING\")",
                                   C["pods"][0]["name"], 14))
            C["deployment"]["ready_replicas"] = 0
            _ramp(C["metrics"]["ready_replicas"], t0 + 45, lambda i: 0)
        for caller in _callers(service):
            if caller not in services:
                continue
            for t in _every(t0 + 10, now, rng.randint(10, 20)):
                services[caller]["logs"].append({"time": t, "pod": services[caller]["_pod"], "previous": False,
                                                 "line": _call_error(caller, service, "connect: connection refused")})
    elif slow:
        _probes_fail = set()
        for caller in _callers(service):
            for t in _every(t0 + 30, now, 30):
                services[caller]["logs"].append({"time": t, "pod": services[caller]["_pod"], "previous": False,
                                                 "line": _call_error(caller, service, "context deadline exceeded", code="DeadlineExceeded")})
    elif fault == "config_error" and service != "frontend":
        for t in _every(t0 + 10, now, 15):
            services["frontend"]["logs"].append({"time": t, "pod": services["frontend"]["_pod"], "previous": False,
                                                 "line": _call_error("frontend", service, "rpc error: code = Internal desc = upstream call failed")})

    probes = {}
    for ep in ENDPOINTS:
        series = []
        for t in [now - window + i * 15 for i in range(window // 15 + 1)]:
            after = t >= t0 + 15
            if after and ep in _probes_fail:
                series.append([t, 0, round(rng.uniform(15, 80), 1)])
            elif after and slow and ep in IMPACT.get(service, []):
                lat = rng.uniform(1800, 6000)
                series.append([t, int(lat < 5000), round(lat, 1)])
            else:
                series.append([t, 1, round(rng.uniform(40, 160), 1)])
        probes[ep] = series

    from .alerting import detect
    alert = detect(probes, now) or {"title": "Manual investigation", "description": "Engineer reports errors.",
                                    "endpoint": "", "started_at": t0}
    for s in services.values():
        s["logs"].sort(key=lambda x: x["time"])
        s["events"].sort(key=lambda x: x["time"])
        s.pop("_pod"); s.pop("_mem_limit")
    rollouts.sort(key=lambda r: r["time"])
    return {"incident_id": f"synth-{fault}-{service}-{seed}", "captured_at": now, "window_minutes": 15,
            "alert": alert, "label": {"service": service, "category": fault, "fault": fault, "synthetic": True},
            "services": services, "rollouts": rollouts, "probes": probes}


# ---- helpers -------------------------------------------------------------------
def _ev(t, typ, reason, msg, obj, count=1):
    return {"time": t, "type": typ, "reason": reason, "message": msg, "object": obj, "count": count}


def _every(start, end, step):
    t = start
    while t < end:
        yield t
        t += step


def _ramp(series, t0, fn):
    i = 0
    for p in series:
        if p[0] >= t0:
            p[1] = fn(i)
            i += 1


def _cut(metrics, t0, names):
    for n in names:
        metrics[n] = [p for p in metrics[n] if p[0] < t0]


def _healthy_line(s, rng):
    if s == "frontend":
        path = rng.choice(["/", "/product/OLJCESPC7Z", "/cart", "/_healthz"])
        return json.dumps({"http.req.path": path, "http.resp.status": 200,
                           "http.resp.took_ms": rng.randint(8, 90), "message": "request complete", "severity": "debug"})
    if s == "redis-cart":
        return "1:M * DB saved on disk"
    if s == "cartservice":
        return "info: cartservice.cartstore.RedisCartStore[0] GetCartAsync called with userId=" + _rand_id(rng, 8)
    return json.dumps({"message": rng.choice(["request served", "conversion request successful",
                                              "[GetQuote] completed request", "received ad request"]), "severity": "info"})


def _startup_line(s):
    return json.dumps({"message": f"starting grpc server at :{ADDR.get(s, 8080)}", "severity": "info"})


def _noise_line(s, rng):
    return json.dumps({"message": rng.choice(["slow GC pause detected (210ms)", "retrying telemetry export",
                                              "profiler: failed to upload profile", "cache miss ratio high"]),
                       "severity": "warning"})


def _call_error(caller, callee, detail, code="Unavailable"):
    if caller == "cartservice" and callee == "redis-cart":
        return ("fail: Microsoft.AspNetCore.Server.Kestrel[13] StackExchange.Redis.RedisConnectionException: "
                f"It was not possible to connect to the redis server(s). {detail}")
    return json.dumps({"message": f"failed to call {callee}", "severity": "error",
                       "error": f"rpc error: code = {code} desc = connection error: desc = \"transport: Error while dialing: {detail}\""
                       if code == "Unavailable" else f"rpc error: code = {code} desc = {detail}"})


def all_scenarios():
    return [(f, s) for f, svcs in FAULT_SERVICES.items() for s in svcs]
