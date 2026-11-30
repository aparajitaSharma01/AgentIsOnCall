# Postmortem: Site-wide slowness after right-sizing

## Summary
Every page took 3-6 seconds for 40 minutes; nothing was down.

## Root cause
A cost-optimization change set currencyservice's CPU limit to a few millicores. The service was throttled more
than 90% of the time; frontend calls currency on every page, so the whole site slowed down.

## Lessons
For latency alerts with no errors, check cpu_throttling on shared services first.
