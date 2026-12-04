COMPOSE := docker compose -f infra/docker-compose.yml

.PHONY: up down reset-infra ps sync lint format test api check-infra migrate migration metrics transcribe segment enrich moderate admin intros publish ann-bench reindex seed-load seed-run seed-status

up:            ## Start Postgres, Redis and S3 storage (SeaweedFS)
	$(COMPOSE) up -d --wait

down:          ## Stop local infrastructure (keeps data)
	$(COMPOSE) down

reset-infra:   ## Stop infrastructure and delete all local data volumes
	$(COMPOSE) down -v

ps:
	$(COMPOSE) ps

sync:          ## Install all Python packages into .venv
	uv sync --all-packages

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

test:
	uv run pytest

api:           ## Run the API with auto-reload on :8000
	uv run uvicorn podtok_api.main:app --reload --port 8000

check-infra:   ## Verify pgvector, Redis and S3 storage are reachable
	$(COMPOSE) exec -T postgres psql -U podtok -d podtok -tAc "SELECT extname FROM pg_extension WHERE extname='vector'"
	$(COMPOSE) exec -T redis redis-cli ping
	@uv run python infra/check_redis_target.py "$$($(COMPOSE) exec -T redis redis-cli info server | grep '^run_id:')"
	curl -fsS -o /dev/null http://localhost:9000/healthz && echo "s3 ok"

ALEMBIC := uv run alembic -c packages/core/alembic.ini

migrate:       ## Apply all database migrations
	$(ALEMBIC) upgrade head

migration:     ## Autogenerate a migration from model changes: make migration m="add foo"
	$(ALEMBIC) revision --autogenerate -m "$(m)"

metrics:       ## Compute daily success metrics (default: yesterday; DAYS=7 to backfill)
	uv run podtok-analytics compute --days $(or $(DAYS),1)
	uv run podtok-analytics report

transcribe:    ## Transcribe pending episodes (STT_BACKEND=deepgram|local; LIMIT=10)
	uv run podtok-ingest transcribe --limit $(or $(LIMIT),10)

segment:       ## Cut transcribed episodes into segments (LIMIT=10)
	uv run podtok-ingest segment --limit $(or $(LIMIT),10)

enrich:        ## Enrich new segments: topics, entities, embedding, audio quality (LIMIT=50)
	uv run podtok-ingest enrich --limit $(or $(LIMIT),50)

moderate:      ## Safety-check enriched segments: approve, or send to human review (LIMIT=50)
	uv run podtok-ingest moderate --limit $(or $(LIMIT),50)

intros:        ## Spoken intros for approved segments (TTS_BACKEND=openai|piper; LIMIT=20)
	uv run podtok-ingest intros --limit $(or $(LIMIT),20)

publish:       ## Cut, normalize (-16 LUFS) and upload approved segments' audio (LIMIT=20)
	uv run podtok-ingest publish --limit $(or $(LIMIT),20)

ann-bench:     ## ANN latency/recall/build-time check on synthetic segments (rolled back)
	uv run podtok-ranking ann-bench --segments 1000 10000

reindex:       ## Rebuild the segment ANN index after bulk loads (doesn't block)
	uv run podtok-ranking reindex

SEED ?= infra/seed/shows.toml

seed-load:     ## Load the seed show list: make seed-load SEED=infra/seed/shows.toml
	uv run podtok-ingest seed load $(SEED)

seed-run:      ## Backfill the seed shows through every stage (STT_BACKEND; Piper intros)
	uv run podtok-ingest seed run --manifest $(SEED)

seed-status:   ## Seed backfill progress per stage and per show, with the commonest errors
	uv run podtok-ingest seed status --manifest $(SEED) --by-show --failures

admin:         ## Grant review-tool access: make admin EMAIL=you@example.com
	uv run podtok-admin grant $(EMAIL)
