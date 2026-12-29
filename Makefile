PYTHON ?= python3
PREFIX ?= $(HOME)/.local

.PHONY: help test lint format pyz install uninstall demo clean

help: ## Show this list
	@awk -F ':.*## ' '/^[a-z]+:.*## / { printf "  make %-10s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

test: ## Run all tests, no packages needed
	$(PYTHON) -m unittest

lint: ## Check the code style (needs ruff)
	ruff check .
	ruff format --check .

format: ## Fix the code style (needs ruff)
	ruff check --fix .
	ruff format .

pyz: ## Build dist/onlyhere.pyz, the whole program in one file
	$(PYTHON) scripts/build_pyz.py

install: pyz ## Build it and copy it to ~/.local/bin (or PREFIX=/usr/local)
	mkdir -p "$(PREFIX)/bin"
	install -m 755 dist/onlyhere.pyz "$(PREFIX)/bin/onlyhere"

uninstall: ## Remove what "make install" copied
	rm -f "$(PREFIX)/bin/onlyhere"

demo: ## Watch it work on a small example project
	PYTHONPATH=src $(PYTHON) -m onlyhere demo

clean: ## Delete build output
	rm -rf dist
