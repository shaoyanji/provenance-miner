.PHONY: all test lint cov demo mine serve clean install

all: lint test

test:
	python3 -m pytest

lint:
	@command -v ruff >/dev/null 2>&1 && ruff check src tests || echo "ruff not installed, skipping"

cov:
	python3 -m pytest --cov --cov-report=term-missing

demo:
	PYTHONPATH=src python3 -m provminer.cli demo --html demo_report.html

mine:
	PYTHONPATH=src python3 -m provminer.cli mine --query "energy" \
		--input examples/candidates.json --known examples/known.txt \
		--out report.md --json report.json --html report.html

serve:
	PYTHONPATH=src python3 -m provminer.cli serve --port 8080

install:
	pip install -e ".[dev]"

clean:
	rm -rf .pytest_cache src/*.egg-info build dist .ruff_cache .coverage htmlcov
	find . -name __pycache__ -type d -exec rm -rf {} +
