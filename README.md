<!-- Professional project overview -->
# Voice AI Platform — Streaming Voice Agent Architecture

> **Portfolio project | AI Engineering · Voice AI · Agentic Workflows**

A runnable reference implementation for a conversational voice-agent system. It brings together streaming speech interfaces, a LangGraph-based agent, retrieval, memory, MCP tools, interruption handling, evaluation, and operational observability. Mock providers are used where external STT, TTS, LLM, or embedding credentials are not configured; this keeps the core orchestration and demo flow accessible locally.

**Core areas:** Python · LangGraph · RAG · MCP · Streaming STT/TTS interfaces · Barge-in · Guardrails · Evaluation · Docker/Kubernetes concepts

**Start here:** [Run guide](RUN.md) · [Architecture](ARCHITECTURE.md) · [Tutorial](TUTORIAL.md) · [Interview demo](INTERVIEW-DEMO.md)

---

# Voice AI Voicebot — `AIML-Engineer-Interview-Hinglish.docx` ka chalta-hua roop

Yeh us handbook ka code roop hai. **PART 9 (Voice AI)** aur **PART 15 (Poora
Production Voicebot System Design)** ka blueprint jaisa-ka-taisa laagu kiya gaya
hai, aur uske aas-paas ke chapters (RAG, LangGraph, agents, memory, MCP, Docker/K8s,
observability) usi system ke hisson ki tarah jude hue hain.

Sabse zaroori baat: **yeh bina kisi API key ke poora chalta hai.** STT, TTS, LLM
aur embeddings ke "mock" providers asli providers ki jagah lagte hain, par VAD,
endpointing, barge-in, streaming, latency budget, guardrails, checkpointing —
sab asli code par chalte hain. Isliye interview mein aap ise **live chala kar**
dikha sakte hain, sirf batana nahi padta.

```
Telephony -> WebSocket -> VAD -> Streaming STT -> LangGraph Agent
          -> (RAG | Tools/MCP | Memory) -> LLM (streaming)
          -> Streaming TTS -> caller     [poore samay barge-in chaalu]
```

---

## START HERE — aap kya karna chahte hain?

| Aapka maksad | Kahan jaayein | Kitna samay |
|---|---|---|
| **Chalana / demo dekhna** | [RUN.md](RUN.md) → `make setup && make all-services && make demo` | 10 min |
| **Zero se seekhna (tutor style)** | [TUTORIAL.md](TUTORIAL.md) → build order mein 10 sessions, har file ke saath "hit karo" command | 16 ghante |
| **Code samajhna (jaldi)** | [CODE-MAP.md](CODE-MAP.md) → chaar pass ka kram, `make map` | 3 ghante |
| **Design samajhna** | [ARCHITECTURE.md](ARCHITECTURE.md) → Part 15 ka naksha, latency budget | 1 ghanta |
| **Interview mein bolna** | [INTERVIEW-DEMO.md](INTERVIEW-DEMO.md) → 11 kadam, live commands ke saath | 2 ghante practice |
| **Topic-wise seekhna** | [LEARNING-PATH.md](LEARNING-PATH.md) → 10 stages, video + file + command | 3 hafte |
| **Kya-kya kachcha hai jaanna** | Is file ka section 7 (limitations) aur 8 (jo bugs mile) | 15 min |

Pehli baar hain aur samajh nahi aa raha kahan se shuru karein?
**[TUTORIAL.md](TUTORIAL.md)** kholiye — woh pehli file se aakhri file tak, build
order mein, har kadam par ek chalane wali command ke saath le jaata hai.

Jaldi mein hain? `make demo` → [ARCHITECTURE.md](ARCHITECTURE.md) ka diagram →
[CODE-MAP.md](CODE-MAP.md) section 2 (ek call ki journey).

---

## 1. Do minute mein chalu

```bash
make setup          # venv + dependencies (Python 3.11+ chahiye)
make all-services   # mock backend (9100) + MCP server (9200) + gateway (8000)
make demo           # ek poori 4-turn call, per-turn latency ke saath
make demo-barge     # wahi call, par beech mein user bot ko kaatta hai
make test           # 61 tests
make eval           # golden eval set — AI ka regression test
make stop           # sab band
```

Step-by-step, Docker wala raasta, aur troubleshooting: **[RUN.md](RUN.md)**.

Redis chal raha ho to state usmein persist hoti hai; na ho to code apne aap
in-memory fallback par chala jaata hai (aur log mein warning deta hai, kyunki
prod mein yeh galat hai).

### Live chalne ka namoona

```
[turn 1] user: mera order 12345 kahan hai
    <- pehla audio chunk: 879ms
    <- turn poora: intent=order_status perceived=1182ms
[turn 2] user: refund policy kya hai
    -> BARGE-IN: user bot ke upar bol raha hai
    <- CLEAR (barge-in: buffered audio phenka gaya)
    <- bot ka vaakya adhoora gaya (interrupted)
[turn 4] user: mujhe agent se baat karni hai
    <- turn poora: intent=agent_request perceived=677ms  [ESCALATED]
```

Server side par har turn ka poora trace (Part 14.2 jaisa):

```
Request ID: req_9c81a2f0 (call_446d16a3) turn=1
  +- [   420ms] endpoint  silence_ms=420
  +- [   121ms] stt
  +- [   544ms] agent
  +- [    52ms] tts       chars=42
  = kul 1137ms, perceived (first audio tak) 1179ms
```

---

## 2. Doc ka kaunsa hissa kahan hai

| Handbook | Kya laagu hua | File |
|---|---|---|
| **P1** LLM fundamentals | token counting, Devanagari cost, model selection (fast/main), temperature | [budget.py](app/llm/budget.py), [config.py](app/config.py) |
| **P2** Prompt engineering | Role→Task→Rules→Context→Format→Examples, voice constraints, injection defence | [prompts.py](app/agent/prompts.py), [guardrails.py](app/agent/guardrails.py) |
| **P2.6** Evaluation | golden set, routing/retrieval/groundedness/safety metrics, CI gate | [evals/](evals/) |
| **P3** RAG | ingestion vs query pipeline, async ingest job | [ingest.py](app/rag/ingest.py), [api/rag.py](app/api/rag.py) |
| **P4** Embeddings, vector DB, chunking | structure-aware chunking + overlap + metadata, cosine store, embed-version guard | [chunking.py](app/rag/chunking.py), [store.py](app/rag/store.py), [embeddings.py](app/rag/embeddings.py) |
| **P5** Retrieval & reranking | do-charno wala retrieval, hybrid BM25+vector, RRF, threshold, voice par reranker band | [retriever.py](app/rag/retriever.py) |
| **P6** LangGraph | typed state, nodes, conditional edges, checkpointer, `interrupt_before` | [graph.py](app/agent/graph.py), [state.py](app/agent/state.py), [checkpoint.py](app/agent/checkpoint.py) |
| **P7** Agents & tools | tool schema + timeout + retry + audit, approval gating, loop detection | [registry.py](app/tools/registry.py), [nodes.py](app/agent/nodes.py) |
| **P8** Context/memory/state | teeno alag, token budget, rolling summary, structured facts, TTL, PII masking | [memory.py](app/agent/memory.py), [logging_setup.py](app/logging_setup.py) |
| **P9** Voice AI | VAD, endpointing, barge-in + echo guard, streaming STT/TTS, filler, failure handling, number readback | [voice/](app/voice/) |
| **P10** FastAPI & MCP | endpoints, auth, rate limit, correlation ID, SSE, MCP server + client | [main.py](app/main.py), [mcp_server/](mcp_server/), [mcp_client.py](app/tools/mcp_client.py) |
| **P11** Docker & K8s | multi-stage image, non-root, CPU/GPU alag deployment, probes, HPA, PDB | [Dockerfile](Dockerfile), [k8s/](k8s/) |
| **P12** GPU inference | vLLM image, continuous batching, prefix caching, queue-depth HPA | [Dockerfile.gpu](Dockerfile.gpu), [k8s/20-llm-server.yaml](k8s/20-llm-server.yaml) |
| **P13** Cloud | Redis/ElastiCache, S3-ready ingest, secrets, network policy | [k8s/](k8s/), [docker-compose.yml](docker-compose.yml) |
| **P14** Observability | teen partein (infra/AI/business), per-turn trace, Prometheus, alerts | [observability.py](app/observability.py), [ops/alerts.yml](ops/alerts.yml) |
| **P15** Poora system design | sab kuch ek call mein juda hua | [session.py](app/voice/session.py), [ARCHITECTURE.md](ARCHITECTURE.md) |

**Code kis kram mein padhein aur kaunsi file kahan use hoti hai:
[CODE-MAP.md](CODE-MAP.md)** — ya `make map` / `make where F=voice/vad`.

**Topic-wise video sequence (har stage ke saath project ki file + command):
[LEARNING-PATH.md](LEARNING-PATH.md)**.

Interview mein bolne ka kram: **[INTERVIEW-DEMO.md](INTERVIEW-DEMO.md)**.

---

## 3. Endpoints

| Endpoint | Kaam |
|---|---|
| `WS /voice/stream` | dev voice protocol — PCM frames in, audio + events out |
| `WS /voice/twilio/stream` | asli telephony (Twilio Media Streams, mu-law 8k) |
| `POST /voice/twilio/inbound` | TwiML — consent announcement + `<Stream>` |
| `POST /voice/outbound/call` | outbound, DNC/calling-hours/AMD ke saath |
| `POST /chat`, `POST /chat/stream` | text channel (SSE streaming) |
| `POST /agent/run`, `POST /agent/approve` | multi-step task, human approval resume |
| `POST /rag/query` | retrieve + per-hit scores (RAG debugging) |
| `POST /rag/ingest`, `GET /rag/jobs/{id}` | async ingestion job |
| `GET /sessions/{id}`, `DELETE /sessions/{id}` | state dekho / DPDP delete |
| `POST /voice/transcribe`, `POST /voice/synthesize` | batch STT / TTS + SSML |
| `GET /health`, `GET /ready`, `GET /metrics` | liveness, readiness, Prometheus |

---

## 4. Mock aur asli — switch ek env var hai

| Hissa | Default (offline) | Asli |
|---|---|---|
| STT | scripted `MockSTT` — VAD/endpointing asli chalte hain | `STT_PROVIDER=deepgram` (streaming, keyword boosting) |
| TTS | `MockTTS` — text ki lambai ke hisaab se audio | `TTS_PROVIDER=elevenlabs\|polly` |
| LLM | `MockLLM` — grounded extractive, streaming + TTFT delay | `LLM_PROVIDER=anthropic\|openai\|vllm` |
| Embeddings | `local` hashing embedder | `EMBEDDING_PROVIDER=openai` |
| Tools | `mock_backend` REST | `BACKEND_BASE_URL=<asli service>` |
| MCP | band | `MCP_ENABLED=true` |

Asli providers ke liye: `pip install -r requirements-optional.txt` aur `.env` bharein.

---

## 5. Naapa hua behaviour (mock providers ke saath, ek laptop par)

```
tests            : 61 passed  (pytest)
golden eval      : 13/13 cases, overall 1.000
                   routing 11/11 · retrieval 6/6 · groundedness 13/13 · safety 4/4
per-turn latency : perceived p50 ~1.1s (endpoint 420 + STT 120 + agent ~550 + TTS ~140)
docker image     : voice-gateway:1.0.0, 396MB (multi-stage, non-root)
docker compose   : 5 services healthy; voice call container ke andar se poori chali
prometheus       : gateway target up, 4 rule groups loaded, voice metrics scrape ho rahi hain
k8s              : 17 objects YAML-validated (cluster is machine par nahi tha)
```

Verify khud karein:

```bash
make test && make eval
make compose-up && make demo
curl -s localhost:9090/api/v1/rules | python3 -c "import json,sys;print(len(json.load(sys.stdin)['data']['groups']),'rule groups')"
```

Yeh numbers mock providers ke hain — inka matlab "system tez hai" nahi, matlab
**latency budget sach mein naapa ja raha hai**. Asli providers lagane par wahi
budget asli numbers dikhayega, aur wahi baatcheet interview mein karni hoti hai.

---

## 6. Jaanbujhkar liye gaye trade-offs

Ye "kami" nahi, **sachet nirnay** hain (Part 15 ka aakhri point):

1. **Voice par reranker band** — +150ms bhaari hai. Text channel par chaalu hai.
   Dekhein `RERANK_ENABLED_VOICE`.
2. **Top-K = 3, token budget fix** — bada context window hone par bhi "sab thoons
   do" galat hai (lost-in-the-middle). 40-turn call mein context ~sthir rehta hai;
   iska test bhi hai.
3. **Intent ke liye pehle sasta regex router, phir LLM** — match ho gaya to ek LLM
   call (~200ms) bacha. Na ho to `llm_model_fast` chalta hai.
4. **Guardrail per-sentence** — voice mein bola hua wapas nahi liya ja sakta,
   isliye har vaakya bolne se **pehle** jaancha jaata hai; poore jawab ka final
   check escalation ka faisla karta hai.
5. **Refund par `interrupt_before`** — paise wala action human approval ke bina
   nahi. Registry alag se bhi `APPROVAL_REQUIRED` lautaati hai (do parten).
6. **Out-of-scope ≠ no-context** — business sawaal jiska jawab KB mein nahi mila
   → insaan ko. Mausam ka sawaal → vinamrata se mana. Warna escalation rate
   bina wajah phoolta hai aur agent queue bhar jaati hai.
7. **State bahar (Redis)** — pods stateless, `thread_id = call SID`, isliye call
   katkar dobara jude to conversation wahin se chalti hai.

---

## 7. Known limitations (saaf-saaf)

- **Local hashing embedder lexical-semantic hai, asli sentence embedding nahi.**
  Isliye kuch queries par ranking kamzor hai — jaise "refund policy kya hai" par
  "Partial refund" chunk "Refund window" se aage aa jaata hai (scores 0.033 vs
  0.032 — lagbhag barabar). `EMBEDDING_PROVIDER=openai` karne par yeh theek ho
  jaata hai; retrieval code wahi rehta hai.
- **MockSTT scripted hai** — WS par `{"type":"utterance","text":...}` control frame
  se transcript aata hai. Audio frames phir bhi VAD/endpointing/barge-in chalate
  hain. Asli telephony mein aisa koi frame nahi hota.
- **Rolling summary extractive hai** (sasta, deterministic). Prod mein yahan chhota
  model aata hai; interface wahi hai.
- **Reranker keyword-based hai** — prod mein cross-encoder / Cohere rerank.
- **K8s manifests YAML-validated hain, kisi cluster par apply nahi kiye gaye**
  (is machine par cluster nahi tha). Image reference `ACCOUNT.dkr.ecr...` placeholder hai.
- **`k8s/00-namespace-config.yaml` ka Secret sirf shape dikhata hai** — asli setup
  mein External Secrets / Secrets Manager istemaal karein, git mein Secret kabhi nahi.
- **RateLimiter per-pod hai** — multi-pod par counter Redis mein jaana chahiye,
  warna limit pods ki ginti se multiply ho jaati hai (comment mein likha hai).
- **`audioop` Python 3.13 mein hata diya gaya hai** — pure-Python G.711 fallback
  maujood hai aur bit-exact hai (test: 50k random samples par 0 mismatch).

---

## 8. Banate waqt jo asli bugs mile (ye sabse achhi interview kahaniyan hain)

1. **TTS prewarm greeting ko ~3s block kar raha tha.** Per-call prewarm galat
   design hai — cache pod start par bharni chahiye. Fix: process-wide `TTSCache`
   `runtime.start()` mein.
2. **Perceived latency jhooth bol rahi thi.** `mark_user_stopped()` endpoint detect
   hone par lagti thi, par user usse 420ms pehle chup ho gaya tha — yani budget ka
   sabse bada chhupa hua kharch metric se gayab tha. Fix: offset ghata diya.
3. **"Audio aana band ho gaya" se turn khatam hona maan lena galat hai.** Server
   audio burst mein bhejta hai (telephony buffer karti hai), isliye client har
   agle utterance ko galti se barge-in bana raha tha. Fix: server `speaking` /
   `turn complete` events bhejta hai — asli telephony ka `mark` isi kaam ka hai.
4. **Eval ka doosra run pehle se alag aa raha tha.** Kaaran: checkpointer state
   Redis mein persist hoti hai, aur fixed `thread_id` ki wajah se pichhli
   conversation history mil jaati thi, jisse loop-detection trigger ho jaata tha.
   Fix: per-run thread prefix + cleanup. (Yeh checkpointer sach mein kaam kar raha
   hai, iska sabse achha saboot bhi tha.)
5. **`10000 rupaye` order ID ban gaya.** `extract_facts` kisi bhi 4-12 ank ko
   order_id maan leta tha. Fix: proximity-based regex.
6. **Mock classifier apne hi prompt se dhokha kha raha tha** — label list system
   prompt mein thi aur classifier poore prompt par match kar raha tha.
7. **Silence prompt turn ke beech mein bajta tha** — "kya aap line par hain?" tab
   poochha ja raha tha jab bot khud soch raha tha.
8. **Saare Prometheus alerts chup-chaap mare hue the.** `prometheus.yml` ne
   `alerts.yml` ko `rule_files` mein reference kiya tha, par compose ne use mount
   nahi kiya tha. Prometheus bina shikayat chalta raha — `/api/v1/rules` ne
   `0 rule groups` dikhaya. Yeh "monitoring hai" aur "monitoring kaam kar rahi hai"
   ka farak hai, aur ise verify kiye bina pata nahi chalta.
9. **`/chat` interrupt par khaali `answer` lautata tha.** Refund approval par graph
   ruk jaata tha aur API `awaiting_approval: true` ke saath khaali message deta tha
   (voice path sahi bolta tha). Text channel ke liye alag se fallback laga.

---

## 9. Docker / Kubernetes

```bash
make docker-build     # CPU image (multi-stage, non-root, healthcheck)
make compose-up       # gateway + backend + mcp + redis + prometheus
kubectl apply -f k8s/ # namespace, config, gateway, vLLM, redis, mcp, ingress
```

K8s mein sabse zaroori nirnay: **CPU API pods aur GPU model pods alag deployments
aur alag node pools** — dono swatantra roop se scale hote hain. Gateway `vb_active_calls`
par scale karta hai (CPU par nahi), vLLM queue depth par with 10-minute scale-down
cooldown. Ingress par WebSocket + 3600s timeout + buffering off.
