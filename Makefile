.PHONY: setup dev test evals e2e up lint

setup:
	cd backend && pip install -e ".[dev]"
	cd frontend && npm install

dev:
	cd backend && uvicorn app.main:app --reload & cd frontend && npm run dev

lint:
	cd backend && ruff check . && ruff format --check . && mypy app
	cd frontend && npm run typecheck

test:
	cd backend && pytest -q

evals:
	cd backend && python -m evals.run_evals -v

e2e:
	cd frontend && npm run e2e

up:
	docker compose up --build
