# Postmortem: Checkout failures after an endpoint migration

## Summary
Checkout failed for all users for 15 minutes; every other page worked.

## Root cause
A config push changed PAYMENT_SERVICE_ADDR in checkoutservice to a port the payment service does not listen on.
All pods stayed healthy, so no infrastructure alert fired; only the checkout probe caught it.

## Lessons
Healthy pods plus errors right after a config change point at the config. Validate addresses before rollout.
