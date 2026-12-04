up:
	docker compose up --build

down:
	docker compose down

test:
	docker compose run --rm intel pytest -q

health:
	curl -s localhost:8000/health && echo && curl -s localhost:8001/health && echo

seed:
	docker compose exec api python -m app.api.replay seed

replay:
	docker compose exec api python -m app.api.replay $(S)

contract:
	cd backend && PLATFORM_ADAPTER=contract_adapter:Adapter python -m pytest ../tests/contract -q

# --- observability and load test (ops/) ---
monitor:
	docker compose up -d prometheus grafana
	@echo "Prometheus http://localhost:9090  Grafana http://localhost:3000 (admin/admin)"

load:
	docker compose --profile load run --rm k6

load-smoke:
	docker compose --profile load run --rm -e PROFILE=smoke k6

# Measured runs on the compose stack (Postgres), from the busiest state in the pack (scenarios B + C).
# Results: ops/results/k6-compose-{steady20,peak50,fallback20}-summary.json
# k6 runs as your user so it can write the summary into ops/results.
REPLAY_BC = curl -sf -X POST localhost:8000/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":["b","c"]}' > /dev/null
K6 = docker compose --profile load run --rm --user "$$(id -u):$$(id -g)"

load-compose:
	$(REPLAY_BC)
	-$(K6) -e PROFILE=steady -e RUN=compose-steady20 k6
	$(K6) -e PROFILE=load -e RUN=compose-peak50 k6

# Intel stopped. The replay changes the data, so the cached intel queue is no longer valid and the
# fallback ranker must answer (stopping intel alone keeps serving the last good intel queue).
# Intel is started again whatever the result.
load-fallback:
	docker compose stop intel
	$(REPLAY_BC)
	$(K6) -e PROFILE=steady -e EXPECT_FALLBACK=1 -e RUN=compose-fallback20 k6; \
	status=$$?; docker compose start intel; exit $$status

# no Docker / no k6: same traffic mix from Python
load-py:
	python ops/loadtest.py --base http://localhost:8000 --users 20 --duration 60

metrics:
	curl -s localhost:8000/metrics && curl -s localhost:8001/metrics

# VPS deploy (docs/DEPLOY.md)
deploy:
	sh scripts/deploy.sh
