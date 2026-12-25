"""OpenRouter LLM client with budget cap and llm_calls logging."""

from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Optional

import yaml

from src.db import DEFAULT_DB_PATH, get_db

logger = logging.getLogger(__name__)

# Per-model cost in USD per token (hard-coded; not from API)
_MODEL_PRICES: dict[str, tuple[float, float]] = {
    "deepseek/deepseek-chat": (0.14 / 1_000_000, 0.28 / 1_000_000),
    "deepseek/deepseek-r1": (0.55 / 1_000_000, 2.19 / 1_000_000),
}


class BudgetExceeded(Exception):
    """Raised when the daily LLM spend cap is reached."""


@dataclass
class LLMResponse:
    call_id: str
    content: str
    reasoning_trace: Optional[str]
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    call_site: str


def _estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    prices = _MODEL_PRICES.get(model)
    if prices is None:
        logger.warning("Unknown model %r — cost_usd set to 0.0", model)
        return 0.0
    in_price, out_price = prices
    return input_tokens * in_price + output_tokens * out_price


class LLMClient:
    def __init__(
        self,
        routing_config_path: str = "llm_routing.yaml",
        db_path: str = DEFAULT_DB_PATH,
    ) -> None:
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            raise EnvironmentError(
                "OPENROUTER_API_KEY environment variable is not set. "
                "Export it before running the evaluator: "
                "export OPENROUTER_API_KEY=your_key_here"
            )

        with open(routing_config_path, "r", encoding="utf-8") as fh:
            self._config = yaml.safe_load(fh)

        import openai

        self._openai = openai.OpenAI(
            api_key=api_key,
            base_url=self._config["provider"]["base_url"],
        )
        self._db_path = db_path

    def call(
        self,
        call_site: str,
        messages: list[dict],
        job_id: Optional[str] = None,
        prompt_version: Optional[str] = None,
    ) -> LLMResponse:
        if call_site not in self._config.get("calls", {}):
            raise KeyError(f"call_site {call_site!r} not found in llm_routing.yaml")

        call_cfg = self._config["calls"][call_site]
        model = call_cfg["model"]
        max_tokens = call_cfg["max_tokens"]
        daily_cap = self._config["budget"]["daily_cap_usd"]
        timeout_s = self._config["provider"]["default_timeout_ms"] / 1000

        # Budget check before API call
        conn = get_db(self._db_path)
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls WHERE date(created_at) = date('now')"
        ).fetchone()
        total_today = row[0]
        conn.close()

        if total_today >= daily_cap:
            raise BudgetExceeded(
                f"Daily cap ${daily_cap:.2f} reached (spent ${total_today:.4f})"
            )

        call_id = uuid.uuid4().hex
        t0 = time.perf_counter()
        succeeded = 0
        response = None
        try:
            response = self._openai.chat.completions.create(
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                timeout=timeout_s,
                extra_headers={
                    "HTTP-Referer": "https://github.com/local/job-agent",
                    "X-Title": "job-agent",
                    "X-Data-Collection": "deny",
                },
            )
            succeeded = 1
        except Exception:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            self._write_llm_call(
                call_id=call_id,
                job_id=job_id,
                call_site=call_site,
                model=model,
                prompt_version=prompt_version,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
                latency_ms=latency_ms,
                succeeded=0,
                reasoning_trace=None,
            )
            raise

        latency_ms = int((time.perf_counter() - t0) * 1000)
        content = response.choices[0].message.content
        reasoning_trace = getattr(response.choices[0].message, "reasoning_content", None)
        input_tokens = response.usage.prompt_tokens
        output_tokens = response.usage.completion_tokens
        cost_usd = _estimate_cost(model, input_tokens, output_tokens)

        self._write_llm_call(
            call_id=call_id,
            job_id=job_id,
            call_site=call_site,
            model=model,
            prompt_version=prompt_version,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            succeeded=succeeded,
            reasoning_trace=reasoning_trace,
        )
        if succeeded:
            self._maybe_write_quality_sample(call_id)

        return LLMResponse(
            call_id=call_id,
            content=content,
            reasoning_trace=reasoning_trace,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            call_site=call_site,
        )

    def _write_llm_call(
        self,
        *,
        call_id: str,
        job_id: Optional[str],
        call_site: str,
        model: str,
        prompt_version: Optional[str],
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        latency_ms: int,
        succeeded: int,
        reasoning_trace: Optional[str],
    ) -> None:
        conn = get_db(self._db_path)
        try:
            conn.execute(
                """INSERT INTO llm_calls
                   (call_id, job_id, call_site, model, prompt_version,
                    input_tokens, output_tokens, cost_usd, latency_ms,
                    succeeded, retry_of, reasoning_trace, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, CURRENT_TIMESTAMP)""",
                (
                    call_id, job_id, call_site, model, prompt_version,
                    input_tokens, output_tokens, cost_usd, latency_ms,
                    succeeded, reasoning_trace,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def _maybe_write_quality_sample(self, call_id: str) -> None:
        """Insert a quality sample row with ~5% probability. Never raises."""
        try:
            import random
            if random.random() >= 0.05:
                return
            sample_id = uuid.uuid4().hex
            conn = get_db(self._db_path)
            conn.execute(
                "INSERT INTO llm_quality_samples (sample_id, call_id) VALUES (?, ?)",
                (sample_id, call_id),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass
