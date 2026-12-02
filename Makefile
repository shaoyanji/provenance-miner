.PHONY: all test lint demo install clean

all: test

test:
	python3 -m pytest

lint:
	@command -v ruff >/dev/null 2>&1 && ruff check src tests || echo "ruff not installed, skipping"

demo:
	PYTHONPATH=src python3 -m provminer.cli demo

install:
	pip install -e .

clean:
	rm -rf .pytest_cache src/*.egg-info build dist
	find . -name __pycache__ -type d -exec rm -rf {} +
