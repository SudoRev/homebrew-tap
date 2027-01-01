# Jira CLI (sudojira) targets
# Included by root Makefile

sudojira-build: ## Build sudojira Docker image
	docker build -t sudojira jira-cli/
	@echo "sudojira Docker image built"

sudojira-rebuild: sudojira-clean ## Rebuild sudojira Docker image (no cache)
	docker build -t sudojira --no-cache jira-cli/
	@echo "sudojira Docker image rebuilt"

sudojira-test: ## Run sudojira tests in Docker (src/ and tests/ bind-mounted; edits take effect without rebuild)
	docker run --rm \
		-v $(CURDIR)/jira-cli/src/sudojira:/usr/local/lib/python3.11/site-packages/sudojira:ro \
		-v $(CURDIR)/jira-cli/tests:/app/tests:ro \
		--entrypoint python sudojira -m pytest tests/ -v

sudojira-lint: ## Lint sudojira code in Docker
	docker run --rm -v $(CURDIR)/jira-cli/tests:/app/tests:ro --entrypoint ruff sudojira check src/ tests/

sudojira-clean: ## Clean sudojira build artifacts
	@rm -rf jira-cli/src/sudojira.egg-info jira-cli/src/sudojira/__pycache__ jira-cli/tests/__pycache__
	@echo "sudojira build artifacts cleaned"

sudojira-help: ## Show sudojira command tree
	./bin/sudojira --help
