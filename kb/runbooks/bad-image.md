# Runbook: ImagePullBackOff / ErrImagePull

## Symptoms
New pods stay Pending with state waiting and reason ImagePullBackOff or ErrImagePull. Events say "Failed to pull
image ... not found" or "manifest unknown". CPU and memory metrics for the service stop because no container runs.
With the Recreate strategy the old pods are already gone, so the service has zero ready replicas.

## Diagnosis
Compare the image in the latest rollout diff with the previous one. Typical causes: a release tag that was never
pushed, a typo in the tag, or a registry permission problem.

## Mitigation
Roll back to the previous image, then fix the CI pipeline so tags are pushed before deploy.
