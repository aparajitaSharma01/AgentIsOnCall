# Runbook: Pods Running but never Ready

## Symptoms
Pods are Running with zero restarts but ready=False, so the Service has no endpoints and callers get
"connection refused". Events show repeated "Readiness probe failed". The application logs look normal (the server
started and is listening).

## Diagnosis
Compare the readiness probe in the deployment with the port the server actually listens on (see its startup log
and the previous probe in the rollout diff). A probe on the wrong port or path keeps healthy pods out of rotation.
If the probe failure says NOT_SERVING instead of connection refused, the probe is fine and the service is reporting
itself unhealthy, often because one of its own dependencies is down.

## Mitigation
Revert the probe change; test probes in staging.
