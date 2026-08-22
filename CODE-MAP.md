# CODE MAP — kaunsi file kahan use hoti hai

Yeh file code samajhne ka **kram** deti hai. Sirf list nahi — "ek call jab aati
hai to kaun-kaun se file, kis kram mein chalti hai" wala raasta.

Line numbers asli hain (`file.py:123`) — seedha wahin khol lijiye.

---

## 0. Padhne ka kram — chaar pass

Random file kholne se code samajh nahi aata. Yeh kram follow karein:

| Pass | Kya padhein | Kyun |
|---|---|---|
| **1. Skeleton** (30 min) | `app/config.py` → `app/main.py` → `app/runtime.py` | Poore system ke knobs, darwaze, aur "kaun kise banata hai" — teen file mein poora naksha |
| **2. Ek call** (1 ghanta) | `app/api/voice_ws.py` → `app/voice/session.py` → `app/voice/vad.py` | Voicebot ka dil. Section 2 ka raasta saath mein rakhein |
| **3. Brain** (1 ghanta) | `app/agent/graph.py` → `app/agent/nodes.py` → `app/agent/state.py` | Faisle kahan hote hain |
| **4. Support layers** | `app/rag/*` → `app/tools/*` → `app/llm/*` → `app/voice/{stt,tts}.py` | Ye sab "brain ko input dene ke tareeke" hain |

Sabse chhota shuruaati raasta agar bilkul time nahi hai:
`config.py` → `session.py:197` (`_handle_turn`) → `nodes.py:265` (`respond`). Bas
teen jagah, aur poora system samajh mein aa jaata hai.

---

## 1. Layers — kaun kisko import kar sakta hai

Niyam: **teer neeche ki taraf hi jaate hain.** Neeche wali layer upar wali ko
kabhi import nahi karti. Isliye `app/voice/vad.py` ko test karne ke liye poora
system chalane ki zaroorat nahi.

```
  LAYER 5   entry points          main.py · api/*.py · mcp_server/server.py
                |
  LAYER 4   orchestration         runtime.py · voice/session.py
                |
  LAYER 3   brain                 agent/graph.py -> agent/nodes.py
                |
  LAYER 2   capabilities          rag/* · tools/* · llm/* · voice/{stt,tts,vad}
                |
  LAYER 1   foundation            config.py · logging_setup.py · observability.py
                                  llm/budget.py · voice/audio.py · voice/normalize.py
```

Yeh naksha **code se generate hota hai**, isliye purana nahi padta:

```bash
make map                    # layers + fan-in + layer violations
make where F=voice/vad      # ek file kya import karti hai, kaun use karti hai
```

Abhi ka nateeja: **koi layer violation nahi** — neeche wali layer ne upar wali ko
kahin import nahi kiya.

**Layer 1 sab jagah use hoti hai** — isliye inhe pehle samajhna sabse zyada
faayda deta hai:

| File | Kitni files use karti hain | Kaam |
|---|---|---|
| `app/config.py` | **21 files** (+8 tests/scripts) | ek hi `Settings` — har knob yahan |
| `app/logging_setup.py` | 21 | JSON logs, correlation ID, PII redaction |
| `app/observability.py` | 9 | Prometheus metrics + `LatencyBudget` (per-turn trace) |
| `app/llm/budget.py` | 3 (+2 tests) | token counting (Devanagari 2 char/token, English 4) |
| `app/voice/audio.py` | 4 (+4 tests/scripts) | mu-law ↔ PCM, RMS energy, tone/silence |
| `app/voice/normalize.py` | 3 (+1 test) | numbers→shabd, SSML, digit readback |

---

## 2. Ek voice call ki poori journey (yahi asli map hai)

### A. Server start (ek baar)

```
app/main.py:41            lifespan()  -> runtime.start()
  └─ app/runtime.py:46    start()
       ├─ rag/embeddings.py  build_embedder()      -> local hashing embedder
       ├─ rag/store.py       VectorStore()         -> vector + BM25 index
       ├─ rag/ingest.py      load_kb()             -> data/kb/*.md -> 19 chunks
       ├─ rag/retriever.py   HybridRetriever()
       ├─ llm/client.py      build_llm()           -> MockLLM / Anthropic / vLLM
       ├─ tools/business.py  (import se 6 tools registry mein register)
       ├─ agent/graph.py     VoiceAgent().start()  -> graph compile
       │    └─ agent/checkpoint.py:  Redis checkpointer (na mile to MemorySaver)
       ├─ agent/memory.py    SessionMemory().connect()
       └─ voice/tts.py:75    prewarm()  -> greeting/filler/handoff cache
```
`/ready` tabhi `true` deta hai jab yeh sab ho chuka ho.

### B. Call connect

```
app/api/voice_ws.py:41    voice_stream()          <- WebSocket khula
  ├─ runtime.new_stt()    -> voice/stt.py   MockSTT / DeepgramSTT
  ├─ runtime.new_tts()    -> voice/tts.py   (shared cache ke saath)
  └─ voice/session.py     CallSession(...)  <- transport callbacks inject
       send_audio / clear_audio / end_call / on_event  <- ye voice_ws.py mein hain

app/voice/session.py:109  start()  -> greeting bolo (cache se, instant)
```

Telephony se aane par wahi `CallSession` banta hai, bas transport alag:
`app/api/telephony.py` (mu-law base64 ↔ PCM, `{"event":"clear"}`, Twilio `mark`).

### C. Har audio frame (20ms)

```
voice_ws.py -> session.py:151  on_frame(frame)
   │
   ├─ agar bot bol raha hai:
   │     voice/vad.py:120  BargeInDetector.check()  -> echo guard
   │        True -> session.py:377  _handle_barge_in()
   │                   ├─ _speak_task.cancel()      # TTS band
   │                   ├─ clear_audio()             # provider buffer khaali
   │                   ├─ _agent_task.cancel()      # LLM generation band
   │                   └─ stt.start_utterance()     # naya turn
   │
   └─ warna:
         voice/vad.py:55   EnergyVAD.process(frame) -> VadEvent
              SPEECH_START     -> stt.start_utterance() + stt.push()
              SPEECH_CONTINUE  -> stt.push(frame)
              SPEECH_END       -> _handle_turn() task shuru   <-- turn yahan banta hai
              LONG_SILENCE     -> _handle_silence()
```

### D. Ek turn (yahan sab kuch milta hai)

```
session.py:197  _handle_turn()
  1. budget = LatencyBudget(...)                      observability.py
     budget.mark_user_stopped(offset=endpoint_ms)     observability.py:127
  2. stt.finalize()                                   voice/stt.py:60
       low confidence -> "dobara boliye", 2 baar fail -> _escalate()
  3. agent.arun(thread_id=call_id, queue=queue)       agent/graph.py:121
       └─ LangGraph chalta hai (Section 3 dekhein)
  4. filler timer: 900ms mein jawab na aaye -> cached filler bajao
  5. _speak_from_queue()                              session.py:318
       queue se vaakya aate hi -> _speak()            session.py:326
          tts.stream(text)  -> send_audio(chunk)      voice/tts.py
          pehla chunk -> budget.mark_first_audio()    observability.py:145
  6. _emit({"type":"turn","state":"complete"})        session.py:369
  7. budget.emit()  -> ek turn_trace log line
```

### E. Turn ke andar graph (agent)

```
agent/graph.py:121  arun()  -> graph.ainvoke(seed, config)
   config["configurable"]["sentence_queue"] = queue   # yahi TTS ka pull hai

agent/nodes.py:72   classify()
   ├─ low STT confidence  -> taiyaar jawab
   ├─ guardrails.py:  detect_injection()
   ├─ loop detection (3 baar wahi baat -> escalate)
   ├─ memory.py:      extract_facts()      -> order_id nikaalo
   ├─ nodes.py:456    fast_route()         -> regex match? LLM call bachao
   └─ warna llm.acomplete(INTENT_PROMPT, model=llm_model_fast)

agent/nodes.py:367  route_after_classify()   <- conditional edge
   order_status -> order_tool     billing -> billing_tool
   refund       -> refund_tool*   policy/other -> rag
   smalltalk    -> smalltalk      agent_request -> escalate

   rag()         -> rag/retriever.py:104  retrieve()
                      ├─ store.vector_search()   + store.lexical_search()
                      ├─ reciprocal_rank_fusion()
                      └─ voice par reranker band, text par chaalu
   order_tool()  -> tools/registry.py:108  call()
                      └─ tools/business.py -> httpx -> mock_backend (port 9100)
                      (MCP_ENABLED=true ho to tools/mcp_client.py se)

agent/nodes.py:265  respond()
   ├─ memory.py:148   build_context()   -> token budget laagu
   ├─ llm.astream()                     -> llm/client.py
   ├─ client.py:216   stream_sentences() -> token stream se vaakya
   ├─ guardrails.py:51 check_sentence()  <- BOLNE SE PEHLE
   └─ queue.put(sentence)               -> session._speak_from_queue uthata hai

agent/nodes.py:333  guardrail()  -> final check -> END ya escalate

* refund_tool par graph RUK jaata hai (interrupt_before).
  Aage badhne ka raasta: api/chat.py approve() -> graph.py:155 aresume()
```

---

## 3. Text channel (`/chat`) ka raasta — chhota hai

```
api/chat.py  chat()
  ├─ deps.py       verify_token() + rate_limit() + correlation_id()
  ├─ schemas.py    ChatRequest / ChatResponse  (validation)
  ├─ runtime.agent.arun(...)   <-- VOICE JAISA HI graph, bas channel="text"
  └─ agent/memory.py  SessionMemory.save()
```

Yeh dhyan dene laayak baat hai: **voice aur text ek hi brain use karte hain.**
Farak sirf teen jagah hai — reranker (voice par band), reply ki lambai
(`max_reply_sentences`), aur system prompt (`prompts.py`).

---

## 4. File-by-file: kaam aur kaun use karta hai

### Entry points (Layer 5)

| File | Kaam | Kaun use karta hai |
|---|---|---|
| `app/main.py` | FastAPI app, middleware, `/health` `/ready` `/metrics` | uvicorn, `tests/test_api.py` |
| `app/api/voice_ws.py` | `WS /voice/stream` dev protocol, batch STT/TTS | main.py |
| `app/api/telephony.py` | Twilio TwiML + media stream, outbound + AMD | main.py |
| `app/api/chat.py` | `/chat` `/chat/stream` `/agent/run` `/agent/approve` `/sessions` | main.py |
| `app/api/rag.py` | `/rag/query` `/rag/ingest` `/rag/jobs` `/rag/stats` | main.py |
| `mcp_server/server.py` | alag process — MCP JSON-RPC (tools/resources/prompts) | uvicorn (port 9200) |
| `mock_backend/main.py` | alag process — order/billing/ticket REST | uvicorn (port 9100), tests, evals |

### Orchestration (Layer 4)

| File | Kaam | Kaun use karta hai |
|---|---|---|
| `app/runtime.py` | ek hi jagah sab banta hai (DI container) | saare 4 api files + main.py |
| `app/voice/session.py` | **call ka orchestrator** — VAD→STT→agent→TTS, barge-in, filler, escalation | voice_ws.py, telephony.py, test_session.py |

### Brain (Layer 3)

| File | Kaam | Kaun use karta hai |
|---|---|---|
| `app/agent/graph.py` | LangGraph banata hai + `VoiceAgent` (`arun`/`aresume`) | runtime.py, session.py, evals, conftest |
| `app/agent/nodes.py` | saare nodes + routing + fast_route | graph.py |
| `app/agent/state.py` | `AgentState` typed schema + reducer | graph.py, nodes.py |
| `app/agent/checkpoint.py` | Redis checkpointer (state persist / resume) | graph.py |
| `app/agent/memory.py` | session store + token budget + facts + summary | nodes.py, runtime.py |
| `app/agent/guardrails.py` | injection detect, per-sentence + final check | nodes.py |
| `app/agent/prompts.py` | system prompts + `FALLBACKS` dictionary | nodes.py, chat.py, runtime.py, session.py |

### Capabilities (Layer 2)

| File | Kaam | Kaun use karta hai |
|---|---|---|
| `app/rag/store.py` | vector + BM25 index, save/load, embed-version guard | retriever, ingest, runtime |
| `app/rag/retriever.py` | hybrid search + RRF + rerank + threshold | nodes.py, api/rag.py, runtime |
| `app/rag/chunking.py` | heading-aware chunking + overlap + metadata | ingest.py, store.py |
| `app/rag/embeddings.py` | local hashing / OpenAI embedder | runtime, evals, scripts |
| `app/rag/ingest.py` | KB load + async ingest | api/rag.py, runtime |
| `app/tools/registry.py` | tool schema, timeout, retry, approval gate, audit | nodes.py, business.py, mcp_client, mcp_server |
| `app/tools/business.py` | 6 asli tools (REST ke upar patli layer) | runtime (import se register hote hain) |
| `app/tools/mcp_client.py` | MCP se tool chalana (optional path) | nodes.py, runtime |
| `app/llm/client.py` | streaming LLM (mock/anthropic/openai/vllm) + `stream_sentences` | nodes.py, graph.py, runtime |
| `app/voice/stt.py` | streaming STT (mock scripted / Deepgram) | session.py, voice_ws.py, runtime |
| `app/voice/tts.py` | streaming TTS + `TTSCache` (mock/ElevenLabs/Polly) | session.py, voice_ws.py, runtime |
| `app/voice/vad.py` | `EnergyVAD` + `BargeInDetector` | session.py, test_voice_units.py |

### Foundation (Layer 1) — Section 1 ki table dekhein

---

## 5. "Mujhe X badalna hai" → kaunsi file

| Kaam | File | Jagah |
|---|---|---|
| Bot kya bolta hai / tone | `app/agent/prompts.py` | `VOICE_SYSTEM_PROMPT`, `FALLBACKS` |
| Naya intent jodna | `app/agent/prompts.py` + `app/agent/nodes.py` | `INTENT_PROMPT` labels, `route_after_classify()`, naya node |
| Naya tool jodna | `app/tools/business.py` | `@registry.tool(...)` — bas itna |
| Tool par approval chahiye | `.env` / `app/config.py` | `HUMAN_APPROVAL_TOOLS` |
| Naya knowledge document | `data/kb/*.md` | front-matter ke saath, restart par ingest |
| Retrieval quality | `app/rag/retriever.py` | `hybrid_alpha`, `retrieval_top_k`, rerank flags |
| Chunking | `app/rag/chunking.py` + config | `chunk_size_tokens`, `chunk_overlap_tokens` |
| Bot beech mein kaat deta hai | `app/config.py` | `ENDPOINT_SILENCE_MS` badhaiye |
| Bot khud ko kaatta hai (echo) | `app/voice/vad.py` | `BargeInDetector.check()` threshold |
| Jawab bahut lamba | `app/config.py` | `MAX_REPLY_SENTENCES` |
| Latency ghatana | `app/agent/memory.py` + config | token budget, `RETRIEVAL_TOP_K`, `fast_route()` |
| Naya metric | `app/observability.py` | phir `ops/alerts.yml` mein alert |
| Naya endpoint | `app/api/*.py` + `app/schemas.py` | phir `main.py` mein router include |
| Asli provider lagana | `.env` sirf | `STT_/TTS_/LLM_/EMBEDDING_PROVIDER` |
| Naya eval case | `evals/golden_set.yaml` | `make eval` |

---

## 6. Debugging: lakshan → file

| Lakshan | Pehle kahan dekhein |
|---|---|
| Jawab galat aa raha hai | `POST /rag/query` chalaiye. Evidence aaya? Nahi → `rag/retriever.py`. Aaya par jawab galat → `agent/nodes.py` `respond()` + `prompts.py` |
| Bot chup hai / aawaz nahi | `voice/vad.py` (endpoint fire hua?), `voice/tts.py` (stream chali?), gateway log mein `turn_trace` |
| Bot beech mein kaat raha hai | `ENDPOINT_SILENCE_MS`, aur `vad.py:55` ka `_threshold()` |
| Barge-in kaam nahi kar raha | `vad.py:120` (echo threshold), `session.py:377`, transport ka `clear_audio()` |
| Har jawab escalate ho raha hai | `agent/guardrails.py` (kaun block kar raha hai — `vb_guardrail_blocks_total{reason}` dekhein) |
| Latency zyada | `turn_trace` ke spans — jo stage bhaari hai wahi file |
| State yaad nahi reh rahi | `agent/checkpoint.py` (Redis mila?), `thread_id` sahi hai? |
| Tool fail | `registry.audit` / log `tool_call`, phir `tools/business.py` |
| Kuch bhi samajh na aaye | `grep '"msg": "turn_trace"' /tmp/vb-gateway.log` — poori kahani ek line mein |

---

## 7. Test files code samajhne ka sabse tez raasta hain

Har test ek behaviour ko naam deta hai. Naya banda code se pehle test padhe:

| Test file | Kya sikhata hai |
|---|---|
| `tests/test_voice_units.py` | VAD, endpointing, barge-in, echo guard, number normalization — bina server |
| `tests/test_rag.py` | chunking, hybrid search, RRF, tenant filter, threshold |
| `tests/test_guardrails_memory.py` | injection, ungrounded numbers, 40-turn token budget |
| `tests/test_agent_flows.py` | 11 asli business flows (order, RAG, escalation, refund approval, tool timeout) |
| `tests/test_session.py` | poora turn, barge-in, STT retry, silence — fake transport par |
| `tests/test_api.py` | HTTP + WebSocket end-to-end, auth, SSE, Twilio TwiML |
| `tests/conftest.py` | **yeh sabse pehle padhein** — poora system bina network kaise khada hota hai |

```bash
.venv/bin/python -m pytest tests/test_agent_flows.py -v   # naam padhiye, code baad mein
```

---

## 8. Do raaste jo dhyan mein rakhein (log mein confuse karte hain)

1. **Tool ke do raaste:** `MCP_ENABLED=false` (default) → `nodes.py` seedha
   `tools/registry.py` call karta hai. `true` → `tools/mcp_client.py` → HTTP →
   `mcp_server/server.py` → *wahi* registry. Dono ek jaisa `ToolResult` dete hain,
   isliye agent ko farak nahi padta — par debugging mein farak padta hai.
2. **Speaking ke do raaste:** streamed vaakya `queue` → `_speak_from_queue()` se
   bolte hain; fallback/escalation ke jawab `_handle_turn` ke ant mein seedha
   `_speak()` se. Isliye kabhi-kabhi ek turn mein `speaking start` do baar dikhta hai.
