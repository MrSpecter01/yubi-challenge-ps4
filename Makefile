VENV_BIN := $(shell if [ -d .venv/bin ]; then echo .venv/bin; else echo ""; fi)
PYTHON := $(if $(VENV_BIN),$(VENV_BIN)/python,python3)
PYTEST := $(if $(VENV_BIN),$(VENV_BIN)/pytest,pytest)
RUFF := $(if $(VENV_BIN),$(VENV_BIN)/ruff,ruff)
VAUDIT := $(if $(VENV_BIN),$(VENV_BIN)/vaudit,vaudit)

.PHONY: run check test demo dashboard docker-demo

run: demo

check:
	$(RUFF) check src tests scripts
	$(PYTEST) tests/unit tests/golden

test:
	$(PYTEST) tests

demo:
	$(VAUDIT) demo

dashboard:
	$(PYTHON) -m streamlit run dashboard/app.py

docker-demo:
	docker build -t vaudit . && docker run --rm -v "$$PWD/out:/app/out" vaudit
