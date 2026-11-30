# Runbook: Service has no endpoints

## Symptoms
Callers get "connection refused" immediately. The deployment reports 0 desired replicas, no pods exist, and
events show "Scaled down replica set ... to 0". Metrics for the service stop.

## Diagnosis
A scale-down does not create a new rollout revision, so recent_changes may show nothing for the service: check the
deployment's replicas field and the events instead. Typical causes are a mistaken manual scale, an autoscaler
misconfiguration, or a cleanup script targeting the wrong deployment.

## Mitigation
Scale back up and find who or what issued the scale-down (audit logs).
