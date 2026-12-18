"""In-process MLX language model for Strands (llm_backend = "mlx"). No server, no Ollama.

MlxModel is OllamaModel with its own stream(): Ollama's request format (OpenAI-style messages and tools, tool calls with
dict arguments) is exactly what a Qwen chat template wants, so format_request is reused. The prompt is rendered with the
model's own chat template, tokens come from mlx_lm, and Qwen's <tool_call>{json}</tool_call> text is turned into Strands
tool-use events.

Two things make it fast enough for voice:
- A KV cache per (system prompt, tool list). The 5 agents each have a long fixed prefix; only the new tail is processed.
- One worker thread owns every MLX call (load and generate). MLX streams belong to the thread that made them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, AsyncGenerator

from strands.models.ollama import OllamaModel

logger = logging.getLogger(__name__)

TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.S)
MAX_CACHES = 8          # 5 agents, a few spare; one entry is about 40 KB per prompt token on a 3B model


def parse_tool_calls(text: str) -> tuple[str, list[dict]]:
    """(text without tool calls, [{name, arguments}]). A call that is not valid JSON is left in the text."""
    calls, keep, pos = [], [], 0
    for m in TOOL_CALL.finditer(text):
        try:
            raw = m.group(1)
            if raw.startswith("{{"):                  # the 3B model often doubles the braces: {{"name": ...}}
                raw = raw[1:]
            d, _ = json.JSONDecoder().raw_decode(raw)   # first JSON object; extra closing braces after it are ignored
            name, args = d["name"], d.get("arguments", {})
            if isinstance(args, str):
                args = json.loads(args)
            calls.append({"name": name, "arguments": args if isinstance(args, dict) else {}})
            keep.append(text[pos:m.start()])
            pos = m.end()
        except (ValueError, KeyError, TypeError):
            continue
    keep.append(text[pos:])
    return "".join(keep).strip(), calls


class MlxModel(OllamaModel):
    _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx")     # shared: one Metal queue
    _lock = threading.Lock()
    _loaded: dict[str, tuple[Any, Any]] = {}

    def __init__(self, model_path: str, **model_config):
        model_config.setdefault("model_id", model_path)
        super().__init__(None, **model_config)
        self.path = model_path
        self.caches: dict[str, tuple[list, list[int]]] = {}
        self.last_stats: dict = {}

    # ---- worker-thread side -------------------------------------------------------------------------------------
    def _load(self):
        with self._lock:
            if self.path not in self._loaded:
                from mlx_lm import load
                self._loaded.clear()                      # one model at a time (16 GB machine)
                self._loaded[self.path] = load(self.path)
            return self._loaded[self.path]

    def _generate(self, request: dict) -> tuple[str, dict]:
        import time
        import mlx.core as mx
        from mlx_lm import stream_generate
        from mlx_lm.models.cache import can_trim_prompt_cache, make_prompt_cache, trim_prompt_cache
        from mlx_lm.sample_utils import make_sampler

        model, tok = self._load()
        tools = request.get("tools") or None
        text = tok.apply_chat_template(request["messages"], tools=tools, add_generation_prompt=True, tokenize=False)
        ids = tok.encode(text)
        opts = request.get("options") or {}
        key = json.dumps([request["messages"][0] if request["messages"][:1] and request["messages"][0]["role"] == "system" else None,
                          tools], sort_keys=True, default=str)
        cache, cached = self.caches.pop(key, (None, []))
        if cache is None or not can_trim_prompt_cache(cache):
            cache, cached = make_prompt_cache(model), []
        n = 0                                              # longest shared prefix; keep at least one token to run
        for a, b in zip(cached, ids):
            if a != b:
                break
            n += 1
        n = min(n, len(ids) - 1)
        if cache and cache[0].offset > n:
            trim_prompt_cache(cache, cache[0].offset - n)
        t0 = time.perf_counter()
        out, first, count = [], None, 0
        sampler = make_sampler(temp=float(opts.get("temperature") or 0.0), top_p=float(opts.get("top_p") or 0.0))
        for r in stream_generate(model, tok, ids[n:], max_tokens=int(opts.get("num_predict") or 512),
                                 sampler=sampler, prompt_cache=cache):
            if first is None:
                first = time.perf_counter() - t0
            out.append(r.text)
            count += 1
        if cache[0].offset > len(ids):                     # drop the generated tokens: the next turn starts from the prompt
            trim_prompt_cache(cache, cache[0].offset - len(ids))
        self.caches[key] = (cache, ids)
        while len(self.caches) > MAX_CACHES:
            self.caches.pop(next(iter(self.caches)))
        mx.clear_cache()
        stats = {"prompt_tokens": len(ids), "reused_tokens": n, "new_tokens": count,
                 "first_token_s": round(first or 0, 3), "total_s": round(time.perf_counter() - t0, 3)}
        return "".join(out), stats

    def warm(self) -> None:
        """Load the weights now (a few seconds) so the first command is not slow."""
        self._pool.submit(self._load).result()

    # ---- Strands side -------------------------------------------------------------------------------------------
    async def stream(self, messages, tool_specs=None, system_prompt=None, *, tool_choice=None, **kwargs) -> AsyncGenerator[dict, None]:
        request = self.format_request(messages, tool_specs, system_prompt)
        loop = asyncio.get_running_loop()
        text, self.last_stats = await loop.run_in_executor(self._pool, self._generate, request)
        logger.info("mlx %s", self.last_stats)
        text, calls = parse_tool_calls(text)
        yield {"messageStart": {"role": "assistant"}}
        if text or not calls:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": text}}}
            yield {"contentBlockStop": {}}
        for c in calls:
            yield {"contentBlockStart": {"start": {"toolUse": {"name": c["name"], "toolUseId": f"tooluse_{uuid.uuid4().hex[:24]}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(c["arguments"])}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if calls else "end_turn"}}
        s = self.last_stats
        yield {"metadata": {"usage": {"inputTokens": s["prompt_tokens"], "outputTokens": s["new_tokens"],
                                      "totalTokens": s["prompt_tokens"] + s["new_tokens"]},
                            "metrics": {"latencyMs": int(s["total_s"] * 1000)}}}
