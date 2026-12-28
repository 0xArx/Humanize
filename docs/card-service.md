# Private agent directory exports

A team directory may need a new agent's contact file for mobile devices and a
two-sided printable card for an event. The optional service calls the same
`card.vcard_text` and `card.pdf_bytes` functions as the CLI. It accepts a small public
contact, renders in memory and returns the bytes. Single-agent installations can
continue using `python3 humanize.py card`.

```mermaid
flowchart LR
    subgraph Host["Owner's workstation"]
        Identity[(Identity)] <--> CLI
        CLI <--> UI[Loopback dashboard]
    end
    subgraph Private["Private namespace"]
        Client[Directory worker] -->|Public fields only| Service[ClusterIP]
        Service --> R[Card renderer pods]
        Secret[Mounted bearer token] --> R
        R -->|vCard or PDF with QR| Client
        Metrics[Prometheus] -->|GET /metrics| R
        HPA[CPU autoscaler] -->|Replica count| R
    end
```

There is deliberately no path from the pods to the workstation. The container
excludes the dashboard, CLI, keystore and store. It has no persistent volume, API
credentials for Kubernetes, or need for outbound traffic. The desktop product keeps
its original dependencies. The optional image pins Gunicorn and Pillow by wheel hash
for Linux arm64 and amd64. Include the bundled font license when redistributing it.

## Try it locally

Use Docker with Compose v2, Python 3.9+ and make. Install Pillow in a disposable
Python environment for the full rendering tests, and Node to run the JavaScript checks.
The test target blocks pip downloads inside test fixtures.

```sh
make test
make dev
make smoke-test
make load-test SECONDS_TO_RUN=10
make stop
```

The local targets use port 18080 on loopback. Set `PORT=18081` on each command to
change it. Setup generates a random token once in the ignored, mode-700 directory
`.humanize/` in this checkout. The file is readable by the unprivileged container
user via a single-file bind mount. On Docker Desktop, if mounting from the checkout
is blocked, run the following from the same shell.

```sh
make setup
local_dir=$(mktemp -d /tmp/humanize-cards.XXXXXXXX)
export CARD_TOKEN_PATH="$local_dir/card-token"
install -m 644 .humanize/card-token "$CARD_TOKEN_PATH"
make dev smoke-test stop
rm "$CARD_TOKEN_PATH"
rmdir "$local_dir"
unset CARD_TOKEN_PATH
```

### Directory client

Send a UTF-8 JSON object with a Content-Length up to 4096 bytes and an
`Authorization: Bearer` header. Use `POST /v1/card.vcf` for a vCard or
`POST /v1/card.pdf` for a print-ready PDF. The only required field is `name`.
The optional fields are `title`, `tagline`, `email`, `phone` (international number,
leading plus and digits) and `website` (HTTPS). Send approved public fields only.
A shared renderer can produce any supplied name and does not verify identity.

```python
import http.client, json
from pathlib import Path

client = http.client.HTTPConnection("127.0.0.1", 18080, timeout=20)
key = Path(".humanize/card-token").read_text().strip()
client.request("POST", "/v1/card.pdf", json.dumps({
    "name": "Ada Vale", "title": "Support", "email": "ada@example.org"
}), {"Content-Type": "application/json", "Authorization": "Bearer " + key})
response = client.getresponse()
if response.status != 200:
    raise RuntimeError(response.status)
Path(".humanize/sample.pdf").write_bytes(response.read())
```

## Rehearse recovery on kind

Install kind, kubectl, Helm 3 and kubeconform. Validation fetches schemas from
the kubeconform default schema registry. Cache or mirror those for disconnected CI.
Use a disposable cluster. These commands target context `kind-humanize`.

```sh
make validate
make cluster-up
make deploy-local
make test-cluster
make cluster-down
```

The drill deletes one renderer pod and verifies its replacement. It changes the CPU
request to force a rollout, then reverts the Helm revision and checks the original
request. A labeled test pod reaches the Service by DNS. A separate port-forward checks
authentication, vCard, PDF, metrics and a short load burst. For manual inspection
start `make port-forward` in a second shell and run `make smoke-test`. Use
`make rollback` after a local upgrade. The dev tag is mutable, so a local rollback
rehearses configuration changes only. An image rollback requires distinct versions.

## Stage and release

1. Build for the destination architecture. Scan the image and publish it through your
   approved private registry. Record the registry digest. The PR workflow builds and
   scans locally on a hosted runner. It never publishes or contacts a customer cluster.
2. Provision a dedicated namespace, a policy-enforcing CNI and encrypted transport
   between workloads. The app serves plain HTTP inside the pod. Use mesh mTLS for
   shared networks and restrict namespace write access, including pod label changes.
   NetworkPolicy limits ingress to pods with `humanize.io/card-client=true` in the
   same namespace and denies egress. Apply this label to approved clients and a
   namespace-local collector. Do not expose this service on public ingress.
3. Provision Secret `humanize-card-token` with key `token` in that namespace through
   your secret manager. Use 32 random bytes encoded as hex. Give the directory worker
   read access only to its copy. Rotation propagates through the mounted directory.
   Each request reloads the token, so coordinate a client change and retry once on
   401 while mounts converge. Keep the secret outside Helm values and Git.
4. Set the target context, namespace, registry repository path and verified digest.
   Review the rendered manifest. After explicit release approval run the staging
   upgrade. Production uses `values-prod.yaml` and requires the metrics API.

```sh
helm upgrade --install cards helm/cards -n "$NAMESPACE" --kube-context "$CONTEXT" \
  -f helm/cards/values-staging.yaml --set-string image.repository="$REPOSITORY" \
  --set-string image.digest="$DIGEST" --atomic --timeout 5m
helm history cards -n "$NAMESPACE" --kube-context "$CONTEXT"
# If a smoke check fails, choose a verified historical revision.
helm rollback cards "$REVISION" -n "$NAMESPACE" --kube-context "$CONTEXT" --wait
```

For an isolated site mirror the built OCI image and chart. Restore them along with
the namespace policy and secret to recover the service. No server-side card database
exists. The directory remains the source for recreating exports.

## Operate it

The image runs a single four-thread worker with one PDF slot. A second simultaneous
PDF request gets 429 and `Retry-After: 1`. Clients should use bounded retries with
jitter. This keeps vCard and health requests responsive. Each replica contributes
one expensive render slot. Production targets 65% of its requested CPU across three
to nine replicas. Pre-scale for known events because CPU collection and pod startup
take time. Staging runs two fixed replicas. Both profiles preserve at least one
available pod during voluntary eviction. Spread constraints prefer separate nodes.

Scrape `/metrics` using the pod annotations or an explicitly configured Prometheus
scrape job. Logs contain format, status and elapsed milliseconds. Never log submitted
contact data in the upstream proxy. These queries show saturation and mean handler
time across all responses by format.

```promql
sum(rate(humanize_card_requests_total{status="429"}[5m]))
sum by (format) (rate(humanize_card_duration_seconds_total[5m]))
  / sum by (format) (rate(humanize_card_requests_total[5m]))
```

| Symptom | Check |
|---|---|
| Missing endpoints | Inspect pod events, Secret key name and `/ready`. A missing or malformed token blocks readiness. `/live` is independent of token rotation. |
| 400 or 413 | Check for unknown keys, invalid values or an oversized request. Never send the complete identity. |
| 429 persists | Check HPA targets and CPU requests with `kubectl describe hpa cards` and `kubectl top pods`. Review client retry rate. |
| 500 on PDFs only | Check image digest, font bundle and memory limits. Run the local smoke test with synthetic inputs. |
| Client timeout | Check the caller namespace, pod label, Service endpoints and policy enforcement. Port-forward alone cannot verify a policy. |

## Local verification record

On 2026-12-28, an arm64 workstation built the container, exercised Docker Compose
and ran the recovery drill above. All three charts rendered and passed strict
schema checks (4, 5 and 6 objects respectively). The kind drill restored service
after a pod deletion, verified the CPU request before and after rollback, and
served both file formats. A five-second run through port-forward received 979
vCards, 17 PDFs and five deliberate PDF throttles. Workload, hardware and the
single forwarded endpoint limit what this says about throughput.

For a separate scale-up check, use a disposable kind cluster with a healthy
Metrics Server. In one terminal run the upgrade, then start the port-forward.

```sh
helm --kube-context kind-humanize -n humanize upgrade cards helm/cards \
  -f helm/cards/values-dev.yaml --atomic \
  --set autoscaling.enabled=true,autoscaling.minReplicas=1,autoscaling.maxReplicas=2,autoscaling.targetCPU=40
make port-forward
```

In a second terminal run `make load-test SECONDS_TO_RUN=58`. Watch in a third
with `kubectl --context kind-humanize -n humanize get hpa -w` or query
the resources separately. On the test machine the HPA increased replicas
from one to two, both Ready, as CPU crossed 40% of the request. A port-forward
pins to one pod, so this checks the scaling decision only. Scale-down, CNI
isolation, cloud installation and production operation were not verified.
