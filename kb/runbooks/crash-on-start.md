# Runbook: Pods in CrashLoopBackOff right after a deploy

## Symptoms
Pods show CrashLoopBackOff with a rising restart count and ready=False. The last termination reason is StartError
or Error. Events include "Back-off restarting failed container" and often "failed to create containerd task"
with "exec ... no such file or directory".

## Diagnosis
StartError with an exec error means the container command or entrypoint is wrong: the binary does not exist in
the image. Check the deployment's command and the most recent rollout diff for a changed command or image.
If the termination reason is OOMKilled instead, use the memory runbook. Previous-container logs are usually empty
for StartError because the process never ran.

## Mitigation
Roll back the deployment (kubectl rollout undo) and fix the command in the manifest.
