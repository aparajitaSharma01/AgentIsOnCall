#!/usr/bin/env bash
# Kubeconfig for the fix-only identity, short-lived token. Point
# AGENTISONCALL_REMEDIATOR_KUBECONFIG at the output.
set -euo pipefail
OUT=${1:-.kube/agentisoncall-remediator.yaml}
DURATION=${DURATION:-8h}
kubectl apply -f "$(dirname "$0")/rbac-remediator.yaml" >/dev/null
mkdir -p "$(dirname "$OUT")"
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
CA=$(kubectl config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')
TOKEN=$(kubectl create token agentisoncall-remediator -n boutique --duration="$DURATION")
cat > "$OUT" <<YAML
apiVersion: v1
kind: Config
clusters: [{name: agentisoncall, cluster: {server: "$SERVER", certificate-authority-data: "$CA"}}]
users: [{name: remediator, user: {token: "$TOKEN"}}]
contexts: [{name: remediator, context: {cluster: agentisoncall, user: remediator, namespace: boutique}}]
current-context: remediator
YAML
chmod 600 "$OUT"
echo "wrote $OUT"
kubectl --kubeconfig "$OUT" auth can-i patch deployments -n boutique
kubectl --kubeconfig "$OUT" auth can-i delete pods -n boutique || true
kubectl --kubeconfig "$OUT" auth can-i get secrets -n boutique || true
