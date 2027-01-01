# Shopify CLI (sudoshop) targets
# Included by root Makefile

sudoshop-build: ## Build sudoshop Docker image
	docker build -t sudoshop shopify-cli/
	@echo "sudoshop Docker image built"

sudoshop-rebuild: sudoshop-clean ## Rebuild sudoshop Docker image (no cache)
	docker build -t sudoshop --no-cache shopify-cli/
	@echo "sudoshop Docker image rebuilt"

sudoshop-test: ## Run sudoshop tests in Docker (src/ and tests/ bind-mounted; edits take effect without rebuild)
	docker run --rm \
		-v $(CURDIR)/shopify-cli/src/sudoshop:/usr/local/lib/python3.11/site-packages/sudoshop:ro \
		-v $(CURDIR)/shopify-cli/tests:/app/tests:ro \
		--entrypoint python sudoshop -m pytest tests/ -v

sudoshop-lint: ## Lint sudoshop code in Docker
	docker run --rm -v $(CURDIR)/shopify-cli/tests:/app/tests:ro --entrypoint ruff sudoshop check src/ tests/

sudoshop-clean: ## Clean sudoshop build artifacts
	@rm -rf shopify-cli/src/sudoshop.egg-info shopify-cli/src/sudoshop/__pycache__ shopify-cli/tests/__pycache__
	@echo "sudoshop build artifacts cleaned"

sudoshop-help: ## Show sudoshop command tree
	./bin/sudoshop --help
