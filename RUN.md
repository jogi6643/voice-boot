# RUN — step by step

Do raaste hain. **Raasta A (local)** demo aur code padhne ke liye behtar hai —
reload chalta hai, logs seedhe dikhte hain. **Raasta B (Docker)** "prod jaisa"
dikhane ke liye hai — 5 services, Prometheus ke saath.

Zaroorat: **Python 3.11+** (code `X | None` syntax istemaal karta hai).
Redis optional hai — na ho to state in-memory fallback par chalti hai.

```bash
python3.11 --version
```

Na mile to: `brew install python@3.11` (macOS) ya
`sudo apt install python3.11 python3.11-venv` (Ubuntu).

---

## Raasta A — local (5 kadam)

### Kadam 1 — project mein jaaiye

```bash
cd ~/Projects/Personal/voice-ai-voicebot
```

### Kadam 2 — venv + dependencies (ek hi baar)

```bash
make setup
```

Yeh `.venv` banata hai, dependencies install karta hai, `.env.example` se `.env`
banata hai, aur ant mein `deps ok` print karta hai. Python 3.11+ na mile to yeh
**saaf-saaf fail hota hai** (chupchaap 3.9 par venv nahi banata).

### Kadam 3 — teen services chalaiye

```bash
make all-services
```

Teen process background mein jaate hain:

| Port | Service | Kaam |
|---|---|---|
| 8000 | voice gateway | FastAPI + WebSocket — asli app |
| 9100 | mock backend | order / billing / ticket REST (tools isko call karte hain) |
| 9200 | MCP server | read-only MCP (JSON-RPC) |

Command khud `/ready` print karti hai. Sab `true` hona chahiye:

```json
{"ready": true, "checks": {"vector_store": true, "llm": true, "tools": true,
 "agent": true, "redis": true, "tts_cache": true}, "detail": {"chunks": "19"}}
```

`ready: false` aaye to `chunks: 0` dekhiye — matlab `data/kb/*.md` load nahi hui.

### Kadam 4 — ek poori call chalaiye

```bash
make demo
```

Aur barge-in wali (user bot ko beech mein kaatta hai):

```bash
make demo-barge
```

### Kadam 5 — band kar dijiye

```bash
make stop
```

Kabhi bhi check karna ho ki kya chal raha hai:

```bash
make status
```

```
SERVICE          PORT     STATUS
gateway          8000     UP
backend          9100     UP
mcp-server       9200     UP
redis            6379     UP
```

---

## Server logs — doosre terminal mein

Sabse kaam ki cheez, per-turn latency trace:

```bash
tail -f /tmp/vb-gateway.log | grep turn_trace
```

Poore logs padhne laayak roop mein (logs JSON hain; `jq` na ho to
`brew install jq`):

```bash
tail -f /tmp/vb-gateway.log | jq -r '"\(.ts) \(.level) \(.msg)"'
```

Baaki do services ke logs `/tmp/vb-backend.log` aur `/tmp/vb-mcp.log` mein hain.

---

## Raasta B — Docker (2 kadam)

```bash
make compose-up
```

Paanch containers uthate hain: gateway, backend, mcp-server, redis, prometheus.
Command khud `/ready` print karti hai. Status dekhne ke liye:

```bash
docker compose ps
```

Sab `healthy` hona chahiye. Ab wahi demo container ke against chalayein:

```bash
make demo
```

Prometheus `http://localhost:9090` par hai. Alerts load hue ya nahi:

```bash
curl -s localhost:9090/api/v1/rules | python3 -c "import json,sys;print(len(json.load(sys.stdin)['data']['groups']),'rule groups')"
```

`4 rule groups` aana chahiye. Band karne ke liye:

```bash
make compose-down
```

---

## Test aur eval (server chalne ki zaroorat nahi)

```bash
make test
```

61 tests. Yeh hermetic hain — aapki `.env` ya machine par chal rahi Redis se
nateeja nahi badalta.

```bash
make eval
```

Golden eval set — routing, retrieval, groundedness, safety, escalation. CI mein
`--fail-under` se deploy rok sakte hain.

```bash
make kb
```

KB ingest + retrieval quality (kaunsi query par kaunsa document aa raha hai).

---

## Code samajhne ke liye

```bash
make map
```

```bash
make where F=voice/session
```

Poora kram [CODE-MAP.md](CODE-MAP.md) mein hai.

---

## Hath se chalana ho (make ke bina)

Teen terminal:

```bash
.venv/bin/uvicorn mock_backend.main:app --port 9100 --reload
```

```bash
MCP_ROLE=read .venv/bin/uvicorn mcp_server.server:app --port 9200 --reload
```

```bash
.venv/bin/uvicorn app.main:app --port 8000 --reload
```

Phir chauthe terminal mein:

```bash
.venv/bin/python scripts/simulate_call.py --barge-in
```

API docs `http://localhost:8000/docs` par khud ban jaate hain (17 endpoints).

---

## Kuch curl commands (jaldi check ke liye)

```bash
curl -s localhost:8000/ready | python3 -m json.tool
```

```bash
curl -s -X POST localhost:8000/chat -H 'X-API-Key: dev-key' -H 'Content-Type: application/json' -d '{"session_id":"t1","message":"mera order 12345 kahan hai"}' | python3 -m json.tool
```

```bash
curl -s -X POST localhost:8000/rag/query -H 'X-API-Key: dev-key' -H 'Content-Type: application/json' -d '{"query":"refund kitne din mein aata hai","top_k":3}' | python3 -m json.tool
```

```bash
curl -s -X POST localhost:9200/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 -m json.tool
```

---

## Dikkat aaye to

| Lakshan | Wajah aur ilaaj |
|---|---|
| `make setup` fail — python3.11 nahi mila | `brew install python@3.11`, phir dobara |
| `ready: false`, `chunks: 0` | `data/kb/*.md` nahi mili — project root se command chalaiye |
| `Address already in use` | purana process chal raha hai: `make stop`, phir `make status` |
| `localhost:8000` khul hi nahi raha | kuch chal hi nahi raha — `make status` chalaiye, DOWN dikhe to `make all-services` |
| demo mein audio 0.0s | gateway nahi chal raha: `curl localhost:8000/health` |
| `401 UNAUTHORIZED` | header missing: `-H 'X-API-Key: dev-key'` |
| Demo dobara chalane par ajeeb jawab | pichhli conversation Redis mein padi hai: `make redis-clean` |
| tool calls fail ho rahe hain | backend nahi chal raha: `curl localhost:9100/health` |
| Docker: `Cannot connect to the Docker daemon` | Docker Desktop chalu kijiye, phir `make compose-up` |
| `make demo` par `turn complete event nahi aaya` | gateway busy/atka hai — `/tmp/vb-gateway.log` dekhiye |

---

## Asli providers lagane ho (optional)

```bash
.venv/bin/pip install -r requirements-optional.txt
```

Phir `.env` mein sirf itna badlein:

```
STT_PROVIDER=deepgram
TTS_PROVIDER=elevenlabs
LLM_PROVIDER=anthropic
EMBEDDING_PROVIDER=openai
DEEPGRAM_API_KEY=...
ELEVENLABS_API_KEY=...
ANTHROPIC_API_KEY=...
OPENAI_API_KEY=...
```

Embedding provider badalne par index rebuild zaroori hai — code khud mismatch
pakadta hai aur load fail karta hai (`embed_version` guard). Gateway restart
karne par KB dobara ingest ho jaati hai.

Asli phone call ke liye telephony tunnel chahiye:

```bash
ngrok http 8000
```

Phir `.env` mein `PUBLIC_WS_HOST=<ngrok-host>` daaliye aur Twilio number ka voice
webhook `https://<ngrok-host>/voice/twilio/inbound` par set kijiye.
