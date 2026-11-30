# Postmortem: Cart and checkout outage caused by redis-cart

## Summary
Users could not view carts or check out for 22 minutes. cartservice pods were failing readiness, which first led
responders to restart cartservice repeatedly without effect.

## Root cause
redis-cart had no running pods after a node drain; cartservice reports NOT_SERVING when it cannot reach redis.
cartservice was a symptom, redis-cart the cause.

## Lessons
When a service fails readiness with NOT_SERVING (not connection refused), check its dependencies before touching it.
