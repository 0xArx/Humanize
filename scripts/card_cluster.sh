#!/bin/sh
# Only use this exercise with a disposable kind cluster.
set -eu
ctx="kind-${1:-humanize}"
k() { kubectl --context "$ctx" -n humanize "$@"; }
h() { helm --kube-context "$ctx" -n humanize "$@"; }
client="cards-check-$$"
tmp=$(mktemp)
forward=''
cleanup() {
    if [ -n "$forward" ]; then kill "$forward" 2>/dev/null || true; wait "$forward" 2>/dev/null || true; fi
    k delete pod "$client" --ignore-not-found --wait=false >/dev/null || true
    rm -f "$tmp"
}
trap cleanup EXIT
selector='app.kubernetes.io/instance=cards'
old=$(k get pods -l "$selector" -o jsonpath='{.items[0].metadata.name}')
k delete pod "$old" --timeout=60s
k rollout status deployment/cards --timeout=120s
k wait --for=condition=Ready pods -l "$selector" --timeout=90s
new=$(k get pods -l "$selector" -o jsonpath='{.items[0].metadata.name}')
test "$old" != "$new"
echo "Recovered from $old to $new"
# Changing the pod CPU request forces a new ReplicaSet.
h upgrade cards helm/cards -f helm/cards/values-dev.yaml --set resources.requests.cpu=175m --atomic --timeout 3m
test "$(k get deploy cards -o jsonpath='{.spec.template.spec.containers[0].resources.requests.cpu}')" = 175m
h rollback cards 0 --wait --timeout 3m
test "$(k get deploy cards -o jsonpath='{.spec.template.spec.containers[0].resources.requests.cpu}')" = 150m
k rollout status deployment/cards --timeout=2m
# Check actual cluster DNS and Service routing independently of port-forward.
k run "$client" --image=humanize-cards:dev --image-pull-policy=Never --restart=Never \
  --labels=humanize.io/card-client=true --overrides='{"spec":{"automountServiceAccountToken":false}}' \
  --command -- python -c 'import http.client as h; c=h.HTTPConnection("cards",8080,timeout=10); c.request("GET","/ready"); assert c.getresponse().status == 200'
k wait --for=jsonpath='{.status.phase}'=Succeeded pod/"$client" --timeout=60s
kubectl --context "$ctx" -n humanize port-forward svc/cards :8080 > "$tmp" 2>&1 &
forward=$!
for i in $(seq 1 30); do
    port=$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\).*/\1/p' "$tmp")
    [ -z "$port" ] || break
    sleep 1
done
test -n "$port"
python3 scripts/card_check.py --port "$port" --load 5
