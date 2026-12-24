PYTHON ?= python3
HOST ?= 127.0.0.1
PORT ?= 8000

.PHONY: help install install-engine dev run test test-fast smoke clean docker-build docker-up docker-down

help: ## Hiển thị các lệnh có sẵn
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

install: ## Cài package + dependency (chưa cài engine OmniVoice)
	$(PYTHON) -m pip install -e ".[dev]"

install-engine: ## Cài engine trong submodule engine/ (kéo theo torch, transformers…)
	$(PYTHON) -m pip install -e ./engine

dev: ## Chạy dev server (tự sinh .env, hot reload)
	HOST=$(HOST) PORT=$(PORT) bash scripts/dev.sh

run: ## Chạy production server
	HOST=$(HOST) PORT=$(PORT) bash scripts/run.sh

test: ## Chạy toàn bộ pytest (engine fake, không cần GPU)
	$(PYTHON) -m pytest tests/ -q

test-fast: ## Chạy pytest dừng ở lỗi đầu tiên
	$(PYTHON) -m pytest tests/ -x -q

smoke: ## Chạy thử engine thật (cần model đã cache + dữ liệu); xem docs/DEPLOYMENT.md
	MOJO_ENGINE=omnivoice MOJO_OMNIVOICE_ENABLE_ASR=false $(PYTHON) -m pytest tests/ -q

clean: ## Dọn cache Python / test
	rm -rf .pytest_cache .ruff_cache build dist *.egg-info
	find . -path ./engine -prune -o -name __pycache__ -type d -exec rm -rf {} +

docker-build: ## Build Docker image
	docker build -t mojo-tts:1.0.0 .

docker-up: ## Chạy bằng docker compose
	docker compose up -d --build

docker-down: ## Dừng docker compose
	docker compose down
