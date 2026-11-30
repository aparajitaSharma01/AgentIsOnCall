# Runbook: First 5 minutes of any Online Boutique alert

## Start from the symptom
Probe alerts describe what users see (an endpoint failing or slow). Map the endpoint to the services on its path:
home and product pages need frontend, productcatalogservice and currencyservice; cart pages also need cartservice
and redis-cart; view_cart needs shippingservice for the quote; checkout additionally needs checkoutservice and
paymentservice. adservice and emailservice failures are absorbed and do not cause user-facing errors.

## Find where the failure originates
The service logging errors is usually a caller, not the culprit. If frontend logs "failed to call X" with
"connection refused", inspect X. If X itself looks unhealthy only because its own dependency is down (for example
cartservice failing readiness while redis-cart has no pods), keep following the chain to the deepest broken service.

## Check what changed
Most incidents start within a few minutes after a rollout, config push or scaling action. Compare the change time
with the alert start time and ask whether the change can mechanically explain the symptom. A logging-level change
on an unrelated service a few minutes earlier is a coincidence, not a cause.
