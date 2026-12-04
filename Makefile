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

# no Docker / no k6: same traffic mix from Python
load-py:
	python ops/loadtest.py --base http://localhost:8000 --users 20 --duration 60

metrics:
	curl -s localhost:8000/metrics && curl -s localhost:8001/metrics

# VPS deploy (docs/DEPLOY.md)
deploy:
	sh scripts/deploy.sh
