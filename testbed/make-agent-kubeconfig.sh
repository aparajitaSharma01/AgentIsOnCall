#!/usr/bin/env bash
# Writes a kubeconfig for the read-only ServiceAccount with a SHORT-LIVED token.
# Re-run when it expires (default 8h). Point AGENTISONCALL_AGENT_KUBECONFIG at the output.
set -euo pipefail
OUT=${1:-.kube/agentisoncall-reader.yaml}
DURATION=${DURATION:-8h}
mkdir -p "$(dirname "$OUT")"
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
CA=$(kubectl config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')
TOKEN=$(kubectl create token agentisoncall-reader -n boutique --duration="$DURATION")
cat > "$OUT" <<YAML
apiVersion: v1
kind: Config
clusters: [{name: agentisoncall, cluster: {server: "$SERVER", certificate-authority-data: "$CA"}}]
users: [{name: agentisoncall-reader, user: {token: "$TOKEN"}}]
contexts: [{name: reader, context: {cluster: agentisoncall, user: agentisoncall-reader, namespace: boutique}}]
current-context: reader
YAML
chmod 600 "$OUT"
echo "wrote $OUT (token valid $DURATION)"
# Sanity checks: reads work, writes are denied.
kubectl --kubeconfig "$OUT" auth can-i list pods -n boutique
kubectl --kubeconfig "$OUT" auth can-i delete pods -n boutique || true
kubectl --kubeconfig "$OUT" auth can-i get secrets -n boutique || true
