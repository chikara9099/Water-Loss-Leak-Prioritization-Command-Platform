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
