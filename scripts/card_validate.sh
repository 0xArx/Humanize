#!/bin/sh
set -eu
chart=helm/cards
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
# A syntactically valid test digest permits offline rendering only.
for env in dev staging prod; do
    set -- -f "$chart/values-$env.yaml"
    if [ "$env" != dev ]; then
        set -- "$@" --set-string "image.digest=sha256:$(printf '%064d' 0)"
    fi
    helm lint --strict "$chart" "$@"
    helm template cards "$chart" -n humanize "$@" > "$tmp"
    kubeconform -strict -summary < "$tmp"
done
if helm template cards "$chart" -f "$chart/values-prod.yaml" >/dev/null 2>&1; then
    echo 'Production rendering accepted a mutable tag' >&2
    exit 1
fi
