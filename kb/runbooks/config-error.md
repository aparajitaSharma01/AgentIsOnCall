# Runbook: Healthy pods, failing requests after a config change

## Symptoms
All pods are Running and ready, restarts are zero, but callers get errors. The changed service logs errors when
calling one of its dependencies: "connection refused" on an unexpected port, or "no such host" for a misspelled
hostname. The dependency itself is healthy.

## Diagnosis
Look at recent rollouts for env var changes, especially *_SERVICE_ADDR or REDIS_ADDR. Compare the new value with
the dependency's real service port. The root cause is the service whose configuration changed, not the dependency
it can no longer reach.

## Mitigation
Revert the config change; add validation of service addresses in CI.
