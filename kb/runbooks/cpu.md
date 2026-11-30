# Runbook: Slow responses and CPU throttling

## Symptoms
Probes succeed but latency rises sharply; some requests time out. Callers log "context deadline exceeded"
(gRPC code DeadlineExceeded). Pods are healthy with no restarts.

## Diagnosis
Query cpu_throttling for services on the slow path. A throttling ratio above about 0.5 means the container wants
more CPU than its limit allows. Check whether a recent rollout lowered resources.limits.cpu (for example to a few
millicores). Low CPU usage combined with high throttling is the signature of a limit that is too small.

## Mitigation
Raise or remove the CPU limit; keep requests realistic so the scheduler places pods correctly.
