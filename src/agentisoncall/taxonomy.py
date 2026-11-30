"""Shared vocabulary for the testbed, the agent and the scorer.

The agent never sees which fault was injected; it only sees this generic
category list, which is the same vocabulary an SRE would use in a postmortem.
"""

# Online Boutique services (https://github.com/GoogleCloudPlatform/microservices-demo)
SERVICES = [
    "frontend",
    "cartservice",
    "productcatalogservice",
    "currencyservice",
    "paymentservice",
    "shippingservice",
    "emailservice",
    "checkoutservice",
    "recommendationservice",
    "adservice",
    "redis-cart",
]

# Which services each service calls (used by the synthetic generator and
# offered to the agent as the "service map" tool).
DEPENDENCIES = {
    "frontend": ["productcatalogservice", "currencyservice", "cartservice",
                 "recommendationservice", "shippingservice", "checkoutservice", "adservice"],
    "checkoutservice": ["productcatalogservice", "shippingservice", "paymentservice",
                        "emailservice", "currencyservice", "cartservice"],
    "recommendationservice": ["productcatalogservice"],
    "cartservice": ["redis-cart"],
    "productcatalogservice": [],
    "currencyservice": [],
    "paymentservice": [],
    "shippingservice": [],
    "emailservice": [],
    "adservice": [],
    "redis-cart": [],
}

CATEGORIES = {
    "crash_on_start": "Container fails to start or exits immediately (CrashLoopBackOff, StartError)",
    "bad_image": "Deployment points at an image that cannot be pulled (ImagePullBackOff / ErrImagePull)",
    "config_error": "A configuration change (env var, flag, address) makes a healthy binary misbehave",
    "memory_exhaustion": "Container exceeds its memory limit and is OOMKilled",
    "cpu_starvation": "Container is CPU-throttled, so requests become slow or time out",
    "no_capacity": "Service has zero ready replicas (scaled to zero / no endpoints)",
    "probe_misconfig": "Health check is misconfigured, so healthy pods are never marked ready",
}


def normalize_service(name: str) -> str:
    n = (name or "").strip().lower().replace("_", "-")
    if n in SERVICES:
        return n
    n2 = n.replace("-", "")
    for s in SERVICES:
        if s.replace("-", "") == n2:
            return s
    return n


def normalize_category(name: str) -> str:
    n = (name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return n if n in CATEGORIES else n
