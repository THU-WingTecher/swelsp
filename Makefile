.PHONY: vendor-patches setup test integration smoke lint clean

PYTHON ?= python3
VENV := .venv

vendor-patches:
	scripts/ops/apply_vendor_patches.sh

setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -e ".[dev]"
	@echo "✅ setup complete. activate: source $(VENV)/bin/activate"

test:
	$(VENV)/bin/pytest tests/unit -v

integration:
	$(VENV)/bin/pytest tests/integration -v --timeout=120

smoke:
	$(VENV)/bin/pytest tests/smoke -v --timeout=600

lint:
	$(VENV)/bin/python -m compileall -q src configs experiments/harness scripts

clean:
	rm -rf $(VENV) __pycache__ src/*.egg-info .pytest_cache
