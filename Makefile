# Makefile - shortcuts for common TrendingAgent tasks.
#
# On Windows, `make` isn't installed by default: either run the commands on the right
# directly, or install make (winget install GnuWin32.Make / choco install make).
#   make help        list targets
#   make setup       first-time install (venv must be active)

PY ?= python

.PHONY: help setup install install-all model test lint check keys sources validate backfill collect \
        detect report run run-api serve stats health cleanup export review clean coldstart brief dashboard gate

help:            ## Show this list
	@$(PY) -c "import re;[print(f'  {m[0]:<12} {m[1]}') for m in re.findall(r'^([a-z-]+):.*?## (.*)$$', open('Makefile', encoding='utf-8').read(), re.M)]"

setup: install model keys  ## First-time setup: install, language model, key check

install:         ## Install with dev + extra-source packages
	$(PY) -m pip install -e ".[dev,sources]"

install-all:     ## Install everything (adds sentence-transformers, scikit-learn, FastAPI)
	$(PY) -m pip install -e ".[all]"

model:           ## Download the spaCy English model
	$(PY) -m spacy download en_core_web_sm

test:            ## Run the test suite (no network)
	$(PY) -m pytest -q

lint:            ## Check code for errors (pip install ruff)
	$(PY) -m ruff check trending_agent scripts tests

check: test lint ## Tests + lint

keys:            ## Test API keys in .env
	$(PY) scripts/check_keys.py

sources:         ## List sources and missing keys
	trend sources

validate:        ## Ping every enabled source, store nothing
	trend validate

backfill:        ## Load 30 days of history for every source that keeps it
	trend backfill --days 30

coldstart:       ## Day one: full backfill (incl. GDELT) + detect + report
	trend coldstart

brief:           ## Analyst briefing for today's top trends
	trend brief

dashboard:       ## Interactive dashboard in your browser
	trend dashboard

gate:            ## Decision gate from your reviews; updates docs/REVIEW_LOG.md
	trend review

collect:         ## One collection pass
	trend collect

detect:          ## Score trends now, with summaries
	trend detect --summarize

report:          ## Write today's markdown + HTML report and open it
	trend report --open

run:             ## Start the scheduler (Ctrl+C to stop)
	trend run

run-api:         ## Scheduler + local API in one process
	trend run --serve

serve:           ## Local API only (http://127.0.0.1:8000/docs)
	trend serve

stats:           ## Volume, errors, disk use
	trend stats

health:          ## Source health, last 7 days
	trend sources --check

cleanup:         ## Delete data past its retention period
	trend cleanup

export:          ## Export current trends to data/exports/
	trend export trends

review:          ## Blank review sheet for today's top 25 (CSV)
	trend export review

clean:           ## Remove caches (keeps your data)
	$(PY) -c "import shutil,pathlib;[shutil.rmtree(p,ignore_errors=True) for p in pathlib.Path('.').rglob('__pycache__')];shutil.rmtree('.pytest_cache',ignore_errors=True);shutil.rmtree('.ruff_cache',ignore_errors=True)"
