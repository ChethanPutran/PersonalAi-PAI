# Running PAI on a local model

PAI can use a model served on your own machine instead of a hosted API (provider `local`). Nothing leaves the host,
there is no API key and no per-token cost. It works with any OpenAI-compatible server: **vLLM** (recommended),
**Ollama**, llama.cpp `llama-server`, LM Studio, SGLang.

## Which model

The planner and the agents need reliable tool use and strict JSON, so a small model plans badly. On one 48 GB GPU
(for example an RTX A6000):

| Model | Size | Use it for |
|---|---|---|
| `Qwen/Qwen3-32B-AWQ` (Ollama: `qwen3:32b`) | ~20 GB at 4-bit | **Default.** Planner, agent and chat. |
| `Qwen/Qwen3-30B-A3B-GPTQ-Int4` | ~17 GB | Very fast (about 3B active parameters); good for the `chat` role (replies and voice). |
| 8B to 14B models | 5 to 10 GB | Fits small GPUs, but plans are noticeably worse. |

A 70B model at 4-bit barely fits one 48 GB GPU and leaves almost no room for context: not worth it.

## 1. Start the model

```bash
scripts/run_llm_local.sh                  # vLLM if installed, otherwise Ollama
scripts/run_llm_local.sh vllm             # Qwen/Qwen3-32B-AWQ on http://localhost:8001/v1
scripts/run_llm_local.sh ollama           # qwen3:32b on http://localhost:11434/v1
scripts/run_llm_local.sh --print-config   # only print the settings of step 2
```

The script uses ONE GPU: the one with the most free memory, or `GPU=1 scripts/run_llm_local.sh`. Other knobs
(environment variables): `MODEL`, `OLLAMA_MODEL`, `PORT`, `MAX_LEN` (context, default 16384; lower it if vLLM runs out
of memory), `GPU_UTIL` (default 0.90), `VLLM_BIN`, `VLLM_API_KEY`.

vLLM is not a PAI dependency (large, CUDA-specific). Install it in its own environment: `pip install vllm`, then
`VLLM_BIN=/path/to/vllm scripts/run_llm_local.sh vllm`. The script starts it with tool calling on
(`--enable-auto-tool-choice --tool-call-parser hermes`) and, for Qwen3, `--reasoning-parser qwen3` so `<think>` text
never reaches replies. Starting by hand: `CUDA_VISIBLE_DEVICES=0 vllm serve Qwen/Qwen3-32B-AWQ --port 8001 --max-model-len 16384 --enable-auto-tool-choice --tool-call-parser hermes --reasoning-parser qwen3`.

The first start downloads the weights (about 20 GB).

### Or in Docker

The `llm-server` service (compose profile `llm-local`) runs vLLM in a container on one GPU. It needs the NVIDIA container
toolkit (`docker info | grep -i nvidia`).

```bash
# .env (all optional): LLM_GPU=0  LLM_MODEL=Qwen/Qwen3-32B-AWQ  LLM_MAX_LEN=16384  HF_TOKEN=...  LLM_API_KEY=...  LLM_BIND=127.0.0.1
docker compose -f docker/docker-compose.yml --profile llm-local up -d llm-server
docker compose -f docker/docker-compose.yml logs -f llm-server     # first start downloads about 20 GB
```

For development use `docker compose -f compose.dev.yaml --profile llm-local up -d` (same service and settings, next to the
backend and the device agent).

Weights are cached in `./models`. The port is published on `127.0.0.1:8001` only, unless `LLM_BIND=<host ip>` is set (for
example the VPN or LAN address); then always set `LLM_API_KEY` as well, since the API has no other login and is plain HTTP.
The healthcheck uses vLLM's `/health`, which needs no key (`/v1/models` does once a key is set). Use `base_url: "http://localhost:8001/v1"` when
PAI runs on the host and `base_url: "http://llm-server:8000/v1"` when `pai-api` runs in the same compose project. If you set
`LLM_API_KEY`, also put it in `.env` as `LLM_PROVIDERS__LOCAL__API_KEY` (the `local` provider's own variable; never
`LLM_PROVIDER__API_KEY`, which would send it to the `airouter` provider). Without it no `Authorization` header is sent.

**Context window.** `LLM_MAX_LEN` is vLLM's `--max-model-len` (default 16384). Qwen3-32B supports about 32K: with
`LLM_MAX_LEN=32768` the KV cache must still fit the GPU at `LLM_GPU_UTIL`. Set the same number under `llm_context.windows`
in `config/config.yaml`, so PAI's token budget guard budgets against what the server really runs with.

## 2. Point PAI at it

A model server is one entry of `llm_providers` (a connection: kind, base URL, key variable), and every route in
`llm_routes` picks a provider and a model, so the local server can serve some routes while a hosted gateway serves others
(design `design_docs/10_llm_and_voice/llm_providers_and_routes.md`). `config/config.yaml` already has a `local` provider
pointing at the compose service; on a bare host change its `base_url`. In the admin panel: Settings -> llm_providers
(add or edit a provider), then Settings -> llm_routes (choose the provider and model of each route). Or in
`config/overrides.yaml`:

```yaml
llm_providers:
  local:
    kind: local
    base_url: "http://localhost:8001/v1"   # Ollama: http://localhost:11434/v1
    models: ["Qwen/Qwen3-32B-AWQ"]         # the name the server serves (Ollama: qwen3:32b), offered in the route picker
llm_routes:                                # every route can be moved; these three are the ones that matter most
  planner: {provider: local, model: "Qwen/Qwen3-32B-AWQ"}
  chat: {provider: local, model: "Qwen/Qwen3-32B-AWQ"}   # or the faster Qwen3-30B-A3B for replies and voice
  agent: {provider: local, model: "Qwen/Qwen3-32B-AWQ"}
```

The full list of routes (planner steps, chat, summaries, tools, admin) is in `config/config.yaml` under `llm_routes` and
in Settings. Apply it without a restart: admin panel "Reload", or `POST /system/reload`. Check with
`.venv/bin/pai-validate-config`.

No key is needed. If you started vLLM with `--api-key` (`VLLM_API_KEY`), name a `.env` variable in the provider's
`api_key_env` (default `LLM_PROVIDERS__LOCAL__API_KEY`) and put the value there; it is then sent as `Authorization: Bearer`.

### Thinking on or off

Qwen3 "thinks" before it answers. That is slow, and it can use up `max_tokens` before any reply or JSON plan is written
(the planner then gets an empty answer). PAI therefore sends `chat_template_kwargs.enable_thinking` with every request to the
`local`-kind provider, from **Settings -> llm_providers -> `thinking`** (config key `llm_providers.<id>.thinking`, default **off**).
Change it in the admin panel, Save, then Reload system: no restart of PAI or of the model server. Turn it on only if you want
reasoning for harder questions and accept the extra latency (raise that provider's `max_tokens` too).

Other clients of the same server (curl, Open WebUI) get the server default instead: `LLM_THINKING=false` in `.env` for the
compose service, `THINKING=false` for `scripts/run_llm_local.sh`. Ollama ignores this key; set its own `think` option.

## 3. Add the model to `config/models.yaml`

PAI warns at startup about a model that is not in the registry, and refuses to treat it as tool-capable. The Qwen3
models above are already listed. For any other model, add an entry:

```yaml
llm:
    - name: "your-model-name"      # exactly the name the server serves
      provider: "local"
      tool_use: "enabled"          # the planner and agent roles need it
      reasoning: "enabled"
      context_length: 32K
      max_output_length: 8K
      input_per_million: 0.0
      output_per_million: 0.0
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Local LLM request failed: ... connection refused` | The server is not running, or the port or `base_url` differs. `curl http://localhost:8001/v1/models` should list the model. |
| HTTP 404 `model ... does not exist` | `model` and `llm_routes` must equal the served name exactly (`ollama list`, or the `vllm serve` argument). |
| Plans are invalid JSON, or tools are never called | The model is too small, or tool calling is off. Use the 32B model and keep `--enable-auto-tool-choice --tool-call-parser hermes`. |
| `<think>...</think>` shows up in replies, or replies are empty | Thinking is on. Turn the provider's `thinking` off (Settings -> llm_providers), and start vLLM with `--reasoning-parser qwen3`. |
| CUDA out of memory | Lower `MAX_LEN` or `GPU_UTIL`, pick a GPU with more free memory (`nvidia-smi`), or use a smaller or more quantized model. |
| Slow replies | Use Qwen3-30B-A3B for `chat`, and keep `chat` on its own route so the planner keeps the bigger model. |
| 30 s or 60 s timeouts on the first request | The model is still loading, or the prompt is long. Raise the provider's `timeout` (`llm_providers.<id>.timeout`). |

## Notes

- `llm_reasoning` (reasoning level per role: `none|minimal|low|medium|high`, default `planner: low`, `chat: none`) works on `local` as an on/off switch per request (`chat_template_kwargs.enable_thinking`): any level but `none` makes that role think, `none` turns it off, and a route with no entry falls back to the provider's `thinking`. vLLM has no graded levels here, so `low` and `high` behave the same. A thinking planner uses more of `max_tokens` and is slower: if plans get cut off, set `planner: none`.
- Cost tracking records 0 for local models (price 0 in `models.yaml`), so usage limits never block them.
- Voice has its own engines (`voice.text_to_speech.provider: piper|espeak`, see `src/pai/voice/README.md`); this page is about the LLM only.
- Tests: `.venv/bin/python -m pytest tests/llm/test_local_provider.py -q`.

## Resource figures in the admin panel

The admin Resources page shows the LLM server's requests, KV cache, CPU and memory from the server's own `/metrics`. Per-GPU
usage needs `nvidia-smi` inside the backend container, which a plain container does not have. Add the override file (it asks
Docker for the read-only `utility` capability, no compute) and name the server's GPU:

```bash
docker compose -f compose.dev.yaml -f compose.gpu-stats.yaml up -d pai-backend
```

`PAI_LLM_GPU_INDEXES` (set by that file from `LLM_GPU`; `0,1` for several) says which GPUs belong to the server, so the page can show their usage under "LLM server". When the backend runs on the host, nothing is needed.
