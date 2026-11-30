#!/usr/bin/env bash
# One-time testbed setup: kind cluster + Prometheus + Online Boutique + prober + read-only RBAC.
# Needs: docker, kind, kubectl, helm. Give Docker >= 8 GB RAM and 4 CPUs.
set -euo pipefail
cd "$(dirname "$0")"
OB_VERSION=${OB_VERSION:-v0.10.2}   # check https://github.com/GoogleCloudPlatform/microservices-demo/releases

kind get clusters | grep -q '^agentisoncall$' || kind create cluster --config kind-config.yaml

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm repo update >/dev/null
helm upgrade --install kps prometheus-community/kube-prometheus-stack -n monitoring --create-namespace \
  -f values-prometheus.yaml --wait --timeout 10m

kubectl create namespace boutique --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -n boutique -f "https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/${OB_VERSION}/release/kubernetes-manifests.yaml"
kubectl -n boutique delete service frontend-external --ignore-not-found   # LoadBalancer is useless on kind

# Recreate strategy: a bad rollout replaces the old pods instead of hiding behind them,
# so faults produce real user impact (the RollingUpdate default would keep the old pod serving).
for d in $(kubectl -n boutique get deploy -o name); do
  kubectl -n boutique patch "$d" -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}' >/dev/null
done

docker build -t agentisoncall-prober:dev prober/
kind load docker-image agentisoncall-prober:dev --name agentisoncall
kubectl apply -f prober/k8s.yaml
kubectl apply -f rbac.yaml

kubectl -n boutique rollout status deploy --timeout=10m
./make-agent-kubeconfig.sh ../.kube/agentisoncall-reader.yaml
echo
echo "Done. Next: ./port-forward.sh (keeps Prometheus on localhost:9090), then 'agentisoncall investigate --live --model large'."
