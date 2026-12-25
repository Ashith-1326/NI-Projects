.PHONY: demo test serve docker lint
demo:
	python -m hil_runner.cli demo
test:
	python -m pytest
serve:
	python -m hil_runner.cli serve --port 8000
docker:
	docker compose up --build
lint:
	ruff check hil_runner tests
