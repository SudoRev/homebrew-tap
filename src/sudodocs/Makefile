# Google Docs CLI (sudodocs) targets
# Included by root Makefile

sudodocs-build: ## Build sudodocs Docker image
	docker build -t sudodocs gdocs-cli/
	@echo "sudodocs Docker image built"

sudodocs-rebuild: sudodocs-clean ## Rebuild sudodocs Docker image (no cache)
	docker build -t sudodocs --no-cache gdocs-cli/
	@echo "sudodocs Docker image rebuilt"

sudodocs-mermaid-build: ## Build sudodocs-mermaid sidecar image (mmdc + chromium)
	docker build -f gdocs-cli/Dockerfile.mermaid -t sudodocs-mermaid gdocs-cli/
	@echo "sudodocs-mermaid sidecar image built"

sudodocs-mermaid-rebuild: ## Rebuild sudodocs-mermaid sidecar image (no cache)
	docker build -f gdocs-cli/Dockerfile.mermaid -t sudodocs-mermaid --no-cache gdocs-cli/
	@echo "sudodocs-mermaid sidecar image rebuilt"

sudodocs-test: ## Run sudodocs tests in Docker (src/ and tests/ bind-mounted; edits take effect without rebuild)
	docker run --rm \
		-v $(CURDIR)/gdocs-cli/src/sudodocs:/usr/local/lib/python3.11/site-packages/sudodocs:ro \
		-v $(CURDIR)/gdocs-cli/tests:/app/tests:ro \
		--entrypoint python sudodocs -m pytest tests/ -v

sudodocs-lint: ## Lint sudodocs code in Docker
	docker run --rm --entrypoint ruff sudodocs check src/ tests/

sudodocs-clean: ## Clean sudodocs build artifacts
	@rm -rf gdocs-cli/src/sudodocs.egg-info gdocs-cli/src/sudodocs/__pycache__ gdocs-cli/tests/__pycache__
	@echo "sudodocs build artifacts cleaned"

sudodocs-help: ## Show sudodocs command tree
	./bin/sudodocs --help
