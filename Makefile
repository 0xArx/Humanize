CLUSTER ?= humanize
PORT ?= 18080
SECONDS_TO_RUN ?= 15
KUBE = kubectl --context kind-$(CLUSTER) --namespace humanize
HELM = helm --kube-context kind-$(CLUSTER) --namespace humanize
COMPOSE = CARD_PORT=$(PORT) docker compose -p humanize-cards
PY = python3
CHART = helm/cards
IMAGE = humanize-cards:dev

.PHONY: setup test build dev stop smoke-test load-test cluster-up cluster-down deploy-local \
        port-forward rollback validate test-cluster

setup: .humanize/card-token

.humanize/card-token:
	@mkdir -p -m 700 .humanize
	@chmod 700 .humanize
	@$(PY) -c 'import secrets; open("$@", "x").write(secrets.token_hex(32))'
	@chmod 644 $@

test:
	PIP_NO_INDEX=1 HUMANIZE_NO_BROWSER=1 $(PY) -m unittest discover -s tests

build:
	docker build -t $(IMAGE) .

dev: setup build
	$(COMPOSE) up --wait --wait-timeout 90

stop:
	$(COMPOSE) down

smoke-test:
	$(PY) scripts/card_check.py --port $(PORT)

load-test:
	$(PY) scripts/card_check.py --port $(PORT) --load $(SECONDS_TO_RUN)

cluster-up:
	kind create cluster --name $(CLUSTER) --wait 120s

cluster-down:
	kind delete cluster --name $(CLUSTER)

deploy-local: setup build
	kind load docker-image $(IMAGE) --name $(CLUSTER)
	$(KUBE) create namespace humanize --dry-run=client -o yaml | $(KUBE) apply -f -
	$(KUBE) create secret generic humanize-card-token --from-file=token=.humanize/card-token \
		--dry-run=client -o yaml | $(KUBE) apply --server-side -f -
	$(HELM) upgrade --install cards $(CHART) -f $(CHART)/values-dev.yaml --atomic --timeout 3m

port-forward:
	$(KUBE) port-forward svc/cards $(PORT):8080

rollback:
	$(HELM) rollback cards 0 --wait --timeout 3m

test-cluster:
	sh scripts/card_cluster.sh $(CLUSTER)

validate:
	sh scripts/card_validate.sh
