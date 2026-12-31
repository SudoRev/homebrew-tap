# sudodeck — SudoRev deck CLI per-package Makefile.
#
# Unlike jira-cli/gdocs-cli/shopify-cli, sudodeck is NOT Docker-wrapped.
# sudodeck runs on the host and orchestrates the existing
# deck-cli/docker-compose.yaml services (marp, slidev, python-pptx,
# figma, thumbnails, gallery) via subprocess. Installing this package
# gives you the `sudodeck` executable in your venv/PATH.
#
# For the heavy-lifting toolchain images (marp/slidev/pptx/figma):
#   sudodeck build images                 # docker compose build
#   sudodeck build images --no-cache      # docker compose build --no-cache
#
# For generating decks, packaging, galleries, and publishing:
#   sudodeck build all --brand brands/matcha.yaml
#   sudodeck permutations --max-parallel 6
#   sudodeck gallery build
#   sudodeck package
#   sudodeck publish --site ../../earlbear-sites --name investor-pitch

.PHONY: help install test lint clean plugins-update

help: ## Show sudodeck command tree
	@which sudodeck >/dev/null 2>&1 && sudodeck --help || \
		echo "sudodeck not on PATH. Add deck-cli/bin to PATH or run: make install"

install: ## Symlink deck-cli/bin/sudodeck into ~/bin (auto-bootstraps venv on first run)
	@mkdir -p "$$HOME/bin"
	@if [ -L "$$HOME/bin/sudodeck" ] || [ -e "$$HOME/bin/sudodeck" ]; then \
		echo "~/bin/sudodeck already exists — leaving it alone."; \
	else \
		ln -s "$(CURDIR)/bin/sudodeck" "$$HOME/bin/sudodeck"; \
		echo "Symlinked $(CURDIR)/bin/sudodeck -> ~/bin/sudodeck"; \
	fi
	@echo ""
	@echo "Ensure ~/bin is on your PATH, then run: sudodeck --help"
	@echo "(First invocation auto-bootstraps $(CURDIR)/.venv — ~10s one-time.)"

test: ## Run sudodeck tests
	pytest tests/ -v

lint: ## Lint sudodeck source
	ruff check src/ tests/

plugins-update: ## Update all SudoRev Claude plugins to latest versions
	@cd /Users/omareid/Workspace/git/earlbear-claude-plugin-marketplace && make update

clean: ## Remove Python build artifacts (does NOT touch dist/output deck artifacts)
	@rm -rf src/sudodeck.egg-info src/sudodeck/__pycache__ \
		src/sudodeck/commands/__pycache__ tests/__pycache__ \
		build *.egg-info .pytest_cache .mypy_cache .ruff_cache
	@echo "sudodeck Python build artifacts cleaned"
	@echo "(deck artifacts under dist/output left intact — use 'sudodeck build clean --all' to remove)"
