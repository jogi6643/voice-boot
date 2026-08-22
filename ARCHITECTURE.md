# Architecture — PART 15 ka naksha, code ke saath

Bolne ka kram hamesha yahi: **user boundary → input processing → brain →
knowledge & tools → LLM → output → infra → monitoring.** Beech se kabhi shuru nahi.

```
                        USER (phone)
                             |
                    Telephony Provider              app/api/telephony.py
                             |
                    Audio over WebSocket
                             |
                             v
                     Voice Gateway (FastAPI)        app/main.py, app/api/voice_ws.py
                             |
                    VAD -> Streaming STT            app/voice/vad.py, app/voice/stt.py
                             |
                             v
                    LangGraph Agent  <---->  Redis  app/agent/graph.py
                     /       |       \              app/agent/checkpoint.py
                    /        |        \
                 RAG       Tools    Guardrails      app/rag/, app/tools/, app/agent/guardrails.py
                  |          |
             Vector DB   MCP / REST                 app/rag/store.py, mcp_server/
                  \        /
                   \      /
                     LLM (vLLM on GPU)              app/llm/client.py, Dockerfile.gpu
                       |
                 Streaming TTS                      app/voice/tts.py
                       |
               Audio over WebSocket
                       |
                     USER

Infrastructure : Docker -> EKS (CPU + GPU node groups)     Dockerfile, k8s/
Observability  : Logs + Metrics + Traces + AI Evaluation   app/observability.py, evals/
```

---

## 1. Graph — brain ka state machine

```
START
  |
  v
classify  (fast regex router -> warna chhota LLM; facts extract; loop detect)
  |
  +-------------+-------------+--------------+-------------+------------+
  |             |             |              |             |            |
  v             v             v              v             v            v
 rag       order_tool    billing_tool   refund_tool*   smalltalk    escalate
  |             |             |              |             |            |
  +-------------+-------------+--------------+-------------+            |
                              |                                        |
                              v                                        |
                          respond   (streaming; per-sentence guardrail) |
                              |                                        |
                              v                                        |
                          guardrail --needs_human--------------------->+
                              |                                        |
                              v                                        v
                             END                                      END

* refund_tool par graph interrupt hota hai — human approval ke bina paisa nahi
```

**Paanch concepts, code mein:**

| Concept | Kahan |
|---|---|
| State | `AgentState` (typed, JSON-serializable) — [state.py](app/agent/state.py) |
| Node | `classify`, `rag`, `order_tool`, `respond`, `guardrail`, `escalate` — [nodes.py](app/agent/nodes.py) |
| Edge / conditional edge | `route_after_classify`, `route_after_guardrail` |
| Checkpointer | `RedisCheckpointSaver` — [checkpoint.py](app/agent/checkpoint.py) |
| Interrupt | `compile(interrupt_before=["refund_tool"])` + `/agent/approve` |

`thread_id = call SID`. Isliye call kat kar dobara jude to conversation wahin se
chalti hai, aur approval ke baad graph wahin se aage badhta hai.

---

## 2. Latency budget — kahan kitna, aur kyun

| Stage | Target (doc) | Code mein kahan | Kaise ghataya |
|---|---|---|---|
| Network / telephony | ~50ms | provider | region caller ke paas (ap-south-1) |
| VAD + endpointing | 150–400ms | `EnergyVAD`, `ENDPOINT_SILENCE_MS=420` | tune karne laayak — budget ka sabse bada chhupa hua kharch |
| STT final transcript | 100–300ms | `stt.finalize()` | streaming STT, partials pehle |
| Agent + RAG + tools | 200–800ms | `agent` span | fast router, Top-K 3, tool timeout 2.5s, voice par reranker band |
| LLM pehla token | 200–500ms | `llm_ttft` | chhota prompt (token budget), streaming on |
| TTS pehla chunk | 100–300ms | `tts` span | streaming TTS + pehle vaakya par bolna shuru |
| **Perceived** | **< 1.2s** | `vb_time_to_first_audio_seconds` | filler + streaming |

**Streaming ka poora chain** (Part 9.2), code mein:
`llm.astream()` → `stream_sentences()` → `asyncio.Queue` → `_speak_from_queue()`
→ `tts.stream()` → `send_audio()`. Pehla vaakya poora hote hi aawaz shuru,
poore jawab ka intezaar nahi.

**Naapne ki imaandari:** `mark_user_stopped(offset_ms=endpoint_silence_ms)` —
endpoint hume 420ms baad pata chalta hai, par user usse pehle chup ho gaya tha.
Yeh offset na ghatayein to endpointing ka samay metric se gayab ho jaata hai aur
dashboard sundar dikhta hai jabki grahak intezaar kar raha hota hai.

---

## 3. Barge-in — chhah kadam, code ke saath

`app/voice/session.py::_handle_barge_in`

1. **VAD ne user ki aawaz pakdi** — `BargeInDetector.check()`, echo guard ke saath:
   threshold `max(2×base, 1.8×echo_estimate)` aur kam se kam 200ms lagatar aawaz.
   Echo ka anumaan `note_outgoing()` se banta hai (jo audio hum bhej rahe hain).
2. **TTS playback turant band** — `_speak_task.cancel()`
3. **Queued audio hataya** — `clear_audio()` → Twilio par `{"event":"clear"}`
   (yeh line barge-in ka dil hai: bina iske provider ka buffer bajta rehta hai)
4. **LLM generation cancel** — `_agent_task.cancel()` (paisa aur baasi jawab bachte hain)
5. **STT naya turn shuru** — `stt.start_utterance()`, `vad.reset()`
6. **State mein adhoora jawab darj** — `_last_partial_answer` agle turn ke facts mein
   jaata hai, taaki agent jaane ki uski baat kaati gayi thi

Echo ka jaal: asli AEC provider-side ya WebRTC AEC se hota hai; yahan ka guard
uska safety net hai, replacement nahi.

---

## 4. Context, memory, state — teen alag cheezein

| | Kya | Kahan |
|---|---|---|
| Context | is call ka model input | `build_context()` — har turn par banta hai |
| Short-term memory | isi session ki baatcheet | Redis `session:{id}`, TTL 24h |
| Long-term memory | sessions ke paar | (hook maujood, is scope mein nahi) |
| State | workflow ka data | LangGraph checkpointer, `thread_id = call SID` |

Har turn ka token budget (Part 8.2 ka hybrid pattern):

```
system prompt (350) + structured facts (120) + rolling summary (220)
+ aakhri 6 turns + RAG Top-3 (1500)  =  ~2700 tokens, 40 turn baad bhi sthir
```

Iska test hai: `test_context_stays_flat_over_long_conversation` — 40 turns ke baad
plateau ±15% ke andar rehna chahiye.

---

## 5. Safety layers

| Layer | Kya rokti hai | Kahan |
|---|---|---|
| Input injection check | "ignore all previous instructions" | `classify` node |
| Retrieved-context injection check | third-party doc mein chhupa aadesh | `rag` node |
| Per-sentence guardrail | ungrounded number, jhootha vaada, prompt leak | `respond` node (bolne se **pehle**) |
| Final answer guardrail | grounding ke bina jawab | `guardrail` node |
| Tool schema validation | galat arguments | `ToolRegistry.call()` |
| Approval gate | refund / disconnection | `interrupt_before` + registry |
| Audit log | kaun, kya, kab, kya nateeja | `registry.audit` |
| PII redaction | log aur store dono se | `logging_setup.redact()` |

Sabse zaroori check: **jawab mein aane wala har number grounding (context +
tool result + user ne jo kaha) mein maujood ho.** Voicebot mein hallucination
sabse zyada numbers mein hoti hai — price, date, ID.

---

## 6. Failure handling (Part 9.6) — code mein kahan

| Sthiti | Behaviour | Kahan |
|---|---|---|
| Khaali / low-confidence transcript | "dobara boliye"; 2 baar fail = transfer | `_handle_turn` |
| Tool timeout | filler, retry, phir safe transfer | `ToolRegistry` + `_tool_update` |
| LLM fail / guardrail violation | pehle se likha safe fallback | `respond` + `FALLBACKS` |
| User teesri baar wahi baat | loop detect → turant escalate | `classify` |
| 8–10s chuppi | "kya aap line par hain?" → phir vinamrata se band | `_handle_silence` |
| "agent se baat karni hai" | turant transfer, bina bahes | `route_after_classify` |
| Escalation | poora transcript + state insaan ko | `_escalate` log |

---

## 7. Observability — teen partein

```
infra    : vb_http_latency_seconds, vb_http_requests_total
AI       : vb_stage_latency_seconds{stage}, vb_llm_ttft_seconds, vb_llm_tokens_total,
           vb_rag_no_context_total / vb_rag_queries_total, vb_tool_calls_total,
           vb_agent_steps, vb_guardrail_blocks_total
voice    : vb_time_to_first_audio_seconds, vb_barge_in_total, vb_stt_retry_total,
           vb_active_calls, vb_call_duration_seconds
business : vb_calls_total, vb_calls_contained_total, vb_escalations_total{reason}
```

Sab kuch `request_id` + `call_id` se juda hai, aur har turn ek `turn_trace` line
deta hai. Alerts [ops/alerts.yml](ops/alerts.yml) mein — sabse zaroori alert
`EscalationRateHigh` hai, kyunki AI crash nahi karta, chupchaap kharab hota hai
aur infra metrics tab bhi hare dikhte rehte hain.

---

## 8. Scaling

| | Gateway (CPU) | Model server (GPU) |
|---|---|---|
| Deployment | `k8s/10-voice-gateway.yaml` | `k8s/20-llm-server.yaml` |
| Replicas | 3 → 20 | 2 → 6 (minimum warm) |
| HPA signal | `vb_active_calls` (CPU par nahi) | `vllm_num_requests_waiting` |
| Scale-down | 300s window | 600s window (cold start minton ka) |
| Rollout | `maxUnavailable: 0`, preStop 15s, grace 120s | `maxUnavailable: 0`, startupProbe 10 min |

State bahar Redis mein hai, isliye pods stateless hain — yahi "stateless service"
ka asli matlab hai.
