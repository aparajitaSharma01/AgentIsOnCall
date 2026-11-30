"""Inject and revert faults on the Online Boutique testbed.

Uses your normal (admin) kubeconfig, never the agent's read-only one.
Each injection is a realistic operator action (a deploy, a config push, a
resource tweak, a scale-down) annotated with a plausible, non-revealing
change-cause, so the agent has to diagnose rather than read the label.
Every fault has randomized parameters (wrong port vs. typo'd host, 8-12Mi,
probe port, image tag...) so incidents of the same type are not identical.
"""
import json
import random
import subprocess

from ..config import settings

FAULTS = ["crash_on_start", "bad_image", "config_error", "memory_exhaustion",
          "cpu_starvation", "no_capacity", "probe_misconfig"]

# Services whose failure produces a user-visible symptom on Online Boutique
# (adservice / emailservice failures are absorbed by the frontend / checkout).
SYMPTOMATIC = ["frontend", "productcatalogservice", "currencyservice", "cartservice", "redis-cart",
               "checkoutservice", "paymentservice", "shippingservice", "recommendationservice"]
APPLICABLE = {
    "crash_on_start": [s for s in SYMPTOMATIC if s != "redis-cart"],
    "bad_image": SYMPTOMATIC,
    "config_error": ["frontend", "checkoutservice", "recommendationservice", "cartservice"],
    "memory_exhaustion": SYMPTOMATIC,
    "cpu_starvation": ["frontend", "currencyservice", "productcatalogservice", "cartservice"],
    "no_capacity": SYMPTOMATIC,
    "probe_misconfig": [s for s in SYMPTOMATIC if s != "redis-cart"],
}
CAUSES = {
    "crash_on_start": ["deploy hotfix build", "release {v}", "switch to new entrypoint"],
    "bad_image": ["release {v}", "deploy {v}"],
    "config_error": ["config update", "update service endpoints", "migrate service discovery"],
    "memory_exhaustion": ["tune resource requests", "right-size containers"],
    "cpu_starvation": ["tune resource requests", "right-size containers", "cost optimization"],
    "probe_misconfig": ["harden health checks", "config update"],
}


def kubectl(*args, check=True, input_=None):
    cmd = ["kubectl", *args, "-n", settings.namespace]
    r = subprocess.run(cmd, capture_output=True, text=True, input=input_, timeout=240)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}: {r.stderr.strip()}")
    return r.stdout


def _deploy(svc):
    return json.loads(kubectl("get", "deployment", svc, "-o", "json"))


def _patch_json(svc, ops):
    kubectl("patch", "deployment", svc, "--type=json", "-p", json.dumps(ops))


def _cause(fault, rng):
    return rng.choice(CAUSES[fault]).format(v=f"v0.10.{rng.randint(3, 9)}")


def inject(fault: str, service: str, seed: int = 0) -> dict:
    """Apply the fault. Returns a label dict describing exactly what was done."""
    if service not in APPLICABLE[fault]:
        raise ValueError(f"{fault} is not applicable to {service}")
    rng = random.Random(f"{fault}:{service}:{seed}")
    d = _deploy(service)
    c = d["spec"]["template"]["spec"]["containers"][0]
    detail = {}
    if fault != "no_capacity":
        kubectl("annotate", "deployment", service, f"kubernetes.io/change-cause={_cause(fault, rng)}", "--overwrite")

    if fault == "crash_on_start":
        binary = rng.choice(["/app/server-v2", "/bin/service", "/usr/local/bin/start"])
        _patch_json(service, [{"op": "add", "path": "/spec/template/spec/containers/0/command", "value": [binary]}])
        detail = {"command": binary}
    elif fault == "bad_image":
        repo = c["image"].rsplit(":", 1)[0]
        tag = rng.choice([f"v0.10.{rng.randint(3, 9)}-rc{rng.randint(1, 3)}", f"v1.{rng.randint(0, 3)}.0", "latest-build"])
        _patch_json(service, [{"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": f"{repo}:{tag}"}])
        detail = {"image": f"{repo}:{tag}"}
    elif fault == "config_error":
        envs = [e for e in c.get("env", []) if e["name"].endswith("_ADDR") and "value" in e
                and e["value"].rpartition(":")[0] in SYMPTOMATIC]  # breaking ad/email calls is invisible to users
        e = rng.choice(envs)
        host, _, port = e["value"].rpartition(":")
        if rng.random() < 0.5:
            new = f"{host}:{int(port) + rng.choice([1, 10, 100])}"
        else:
            new = f"{host.replace('service', '-service', 1) if 'service' in host else host + '-svc'}:{port}"
        kubectl("set", "env", f"deployment/{service}", f"{e['name']}={new}")
        detail = {"env": e["name"], "old": e["value"], "new": new}
    elif fault == "memory_exhaustion":
        mem = rng.choice(["8Mi", "10Mi", "12Mi"])
        kubectl("set", "resources", f"deployment/{service}", f"--limits=memory={mem}", f"--requests=memory={mem}")
        detail = {"memory_limit": mem}
    elif fault == "cpu_starvation":
        cpu = rng.choice(["2m", "5m", "10m"])
        kubectl("set", "resources", f"deployment/{service}", f"--limits=cpu={cpu}", f"--requests=cpu={cpu}")
        detail = {"cpu_limit": cpu}
    elif fault == "no_capacity":
        kubectl("scale", f"deployment/{service}", "--replicas=0")
        detail = {"replicas": 0}
    elif fault == "probe_misconfig":
        port = rng.choice([9, 81, 6000, 65000])
        probe = {"tcpSocket": {"port": port}, "periodSeconds": 5, "failureThreshold": 1}
        _patch_json(service, [{"op": "add", "path": "/spec/template/spec/containers/0/readinessProbe", "value": probe}])
        detail = {"readiness_port": port}
    else:
        raise ValueError(fault)
    return {"service": service, "category": fault, "fault": fault, "seed": seed, "detail": detail}


def revert(label: dict, replicas: int = 1):
    svc = label["service"]
    if label["fault"] == "no_capacity":
        kubectl("scale", f"deployment/{svc}", f"--replicas={replicas}")
    else:
        kubectl("annotate", "deployment", svc, "kubernetes.io/change-cause=rollback", "--overwrite")
        kubectl("rollout", "undo", f"deployment/{svc}")
    kubectl("rollout", "status", f"deployment/{svc}", "--timeout=240s", check=False)
