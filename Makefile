# Voice AI Voicebot — sab kuch ek jagah se
PY := .venv/bin/python
PIP := .venv/bin/pip
UVICORN := .venv/bin/uvicorn

.DEFAULT_GOAL := help
.PHONY: help setup run backend mcp all-services status test eval demo demo-barge kb map where docker-build compose-up compose-down clean redis-clean stop

help: ## ye list dikhao
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## venv banao aur dependencies install karo (Python 3.11+ chahiye)
	@# 3.11+ zaroori hai (code `X | None` syntax istemaal karta hai). Chupchaap
	@# 3.9 par venv banane se baad mein confusing error aate hain, isliye yahan
	@# saaf-saaf fail hote hain.
	@PY311=$$(command -v python3.11 || command -v python3.12 || command -v python3.13); 	if [ -z "$$PY311" ]; then 	  echo "ERROR: python3.11+ nahi mila."; 	  echo "  macOS : brew install python@3.11"; 	  echo "  Ubuntu: sudo apt install python3.11 python3.11-venv"; 	  exit 1; 	fi; 	echo "using $$PY311 ($$($$PY311 --version))"; 	$$PY311 -m venv .venv
	$(PIP) install -q --upgrade pip
	$(PIP) install -r requirements-dev.txt
	@cp -n .env.example .env 2>/dev/null || true
	@$(PY) -c "import fastapi, langgraph, redis, numpy, prometheus_client; print('deps ok')"
	@echo ""
	@echo "Setup done. Agla kadam:  make all-services  phir  make demo"

run: ## voice gateway chalao (port 8000)
	$(UVICORN) app.main:app --host 0.0.0.0 --port 8000 --reload

backend: ## mock enterprise REST backend chalao (port 9100)
	$(UVICORN) mock_backend.main:app --port 9100 --reload

mcp: ## MCP server chalao, read-only role (port 9200)
	MCP_ROLE=read $(UVICORN) mcp_server.server:app --port 9200 --reload

all-services: ## backend + mcp + gateway, teeno background mein
	@# nohup: terminal band karne par bhi services chalti rahein. Bina iske
	@# SIGHUP par mar jaati hain aur "port 8000 par kuch nahi hai" wali
	@# confusion hoti hai.
	@$(MAKE) -s stop
	@nohup $(UVICORN) mock_backend.main:app --port 9100 > /tmp/vb-backend.log 2>&1 &
	@MCP_ROLE=read nohup $(UVICORN) mcp_server.server:app --port 9200 > /tmp/vb-mcp.log 2>&1 &
	@sleep 2
	@nohup $(UVICORN) app.main:app --port 8000 > /tmp/vb-gateway.log 2>&1 &
	@sleep 4
	@curl -s localhost:8000/ready | $(PY) -m json.tool || \
	  (echo "gateway upar nahi aaya — /tmp/vb-gateway.log dekhiye"; tail -20 /tmp/vb-gateway.log; exit 1)
	@echo ""
	@echo "logs: /tmp/vb-gateway.log  /tmp/vb-backend.log  /tmp/vb-mcp.log"
	@echo "status dekhne ke liye: make status   |   band karne ke liye: make stop"

status: ## kaun sa service chal raha hai, kaun nahi
	@printf "%-16s %-8s %s\n" SERVICE PORT STATUS
	@for pair in "gateway 8000 /health" "backend 9100 /health" "mcp-server 9200 /health"; do \
	  set -- $$pair; \
	  if curl -sf -m 2 "localhost:$$2$$3" > /dev/null 2>&1; then st="UP"; \
	  elif lsof -nP -iTCP:$$2 -sTCP:LISTEN > /dev/null 2>&1; then st="PORT BUSY (kuch aur chal raha hai)"; \
	  else st="DOWN"; fi; \
	  printf "%-16s %-8s %s\n" "$$1" "$$2" "$$st"; \
	done
	@if redis-cli ping > /dev/null 2>&1; then echo "redis            6379     UP"; \
	 else echo "redis            6379     DOWN (theek hai — in-memory fallback chalega)"; fi

stop: ## background services band karo (8000 / 9100 / 9200)
	@# Port se maarte hain, `pkill -f` se nahi.
	@# Wajah: `sh -c 'pkill -f "uvicorn mcp_server.server:app"'` ki apni command
	@# line mein wahi pattern hota hai, isliye pkill apne hi parent shell ko
	@# maar deta hai aur asli process kabhi-kabhi bach jaata hai. Yeh flaky bug
	@# tha — ek service chalti reh jaati thi aur "port busy" wali confusion hoti thi.
	@for port in 8000 9100 9200; do \
	  pids=$$(lsof -ti tcp:$$port -sTCP:LISTEN 2>/dev/null); \
	  if [ -n "$$pids" ]; then kill $$pids 2>/dev/null || true; fi; \
	done
	@sleep 1
	@for port in 8000 9100 9200; do \
	  pids=$$(lsof -ti tcp:$$port -sTCP:LISTEN 2>/dev/null); \
	  if [ -n "$$pids" ]; then kill -9 $$pids 2>/dev/null || true; fi; \
	done
	@echo "stopped"

test: ## poore test suite chalao
	$(PY) -m pytest -q

eval: ## golden eval set chalao (AI ka regression test)
	$(PY) evals/run_eval.py --fail-under 0.85 --json-out eval-report.json

map: ## code ka naksha — layers, kaun kisko use karta hai, layer violations
	$(PY) scripts/code_map.py

where: ## ek file ka rishta dekho:  make where F=voice/vad
	$(PY) scripts/code_map.py $(F)

kb: ## KB ingest aur retrieval quality dekho
	$(PY) scripts/seed_kb.py

demo: ## ek poori call simulate karo (gateway chalna chahiye)
	$(PY) scripts/simulate_call.py

demo-barge: ## barge-in ke saath call simulate karo
	$(PY) scripts/simulate_call.py --barge-in

docker-build: ## CPU image banao
	docker build -t voice-gateway:1.0.0 .

compose-up: ## poora stack docker compose se
	docker compose up --build -d
	@sleep 8
	@curl -s localhost:8000/ready | $(PY) -m json.tool

compose-down:
	docker compose down -v

redis-clean: ## checkpoint + session state mitao (fresh demo ke liye)
	@# while-read loop, xargs nahi: key mein space ho sakta hai (call SID user
	@# text se ban sakta hai), aur `xargs redis-cli del` aise key par fail karta hai
	-@for pat in 'cp:*' 'session:*'; do \
	  redis-cli --scan --pattern "$$pat" 2>/dev/null | while IFS= read -r k; do \
	    redis-cli del "$$k" > /dev/null; \
	  done; \
	done
	@echo "state cleared ($$(redis-cli --scan --pattern 'cp:*' 2>/dev/null | wc -l | tr -d ' ') checkpoint keys bachi)"

clean:
	rm -rf .pytest_cache __pycache__ */__pycache__ */*/__pycache__ eval-report.json
