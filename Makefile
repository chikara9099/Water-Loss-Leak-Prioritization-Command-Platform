up:
	docker compose up --build

down:
	docker compose down

test:
	docker compose run --rm intel pytest -q

health:
	curl -s localhost:8000/health && echo && curl -s localhost:8001/health && echo
