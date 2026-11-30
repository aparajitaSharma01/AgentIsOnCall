# Runbook: OOMKilled containers

## Symptoms
Restart count keeps increasing, last termination reason is OOMKilled, pods alternate between Running and
CrashLoopBackOff. memory_limit_ratio sits near 1.0 right before each restart.

## Diagnosis
Distinguish a lowered limit from a real leak. If the latest rollout lowered resources.limits.memory far below the
service's normal working set, the limit is the cause. If limits did not change and memory climbs steadily over
time, suspect a leak or a traffic-driven increase.

## Mitigation
Restore the previous memory limit; size limits from observed p99 working set plus headroom.
