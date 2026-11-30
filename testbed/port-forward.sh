#!/usr/bin/env bash
# Prometheus on localhost:9090 for the agent and the campaign runner.
exec kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-prometheus 9090:9090
