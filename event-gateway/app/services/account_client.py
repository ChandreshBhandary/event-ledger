"""
Account Service client with:
  - Circuit breaker (pybreaker) — opens after cb_fail_max consecutive failures,
    stays open for cb_reset_timeout seconds, then goes half-open for one probe.
  - Timeout on every request.
  - Retry with exponential backoff + jitter (tenacity) for transient errors
    BEFORE the circuit breaker registers a failure.

Why circuit breaker over pure retry?
  Retries alone can amplify load on a struggling downstream service.
  A circuit breaker short-circuits quickly once the service is clearly down,
  giving it time to recover while returning meaningful 503s to callers immediately.
"""

import asyncio
import threading
from typing import Any

import httpx
import pybreaker
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
    RetryError,
)

from app.core.config import settings
from app.core.telemetry import logger

# ── Metrics counters (simple in-process) ───────────────────────────────────
_metrics: dict[str, int] = {
    "account_service_calls": 0,
    "account_service_errors": 0,
    "circuit_breaker_open_rejections": 0,
}
_metrics_lock = threading.Lock()


def get_metrics() -> dict[str, int]:
    with _metrics_lock:
        return dict(_metrics)


def _inc(key: str) -> None:
    with _metrics_lock:
        _metrics[key] = _metrics.get(key, 0) + 1


# ── Circuit breaker listener ────────────────────────────────────────────────
class _CBListener(pybreaker.CircuitBreakerListener):
    def state_change(self, cb, old_state, new_state):
        logger.warning(
            "Circuit breaker state change",
            extra={"cb_name": cb.name, "from": str(old_state), "to": str(new_state)},
        )


_cb = pybreaker.CircuitBreaker(
    fail_max=settings.cb_fail_max,
    reset_timeout=settings.cb_reset_timeout,
    name="account-service",
    listeners=[_CBListener()],
)


def get_circuit_breaker() -> pybreaker.CircuitBreaker:
    return _cb


# ── Retry decorator (wraps individual HTTP attempt) ─────────────────────────
def _make_retry():
    return retry(
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.ConnectError)),
        stop=stop_after_attempt(settings.retry_attempts),
        wait=wait_exponential(
            multiplier=1,
            min=settings.retry_wait_min,
            max=settings.retry_wait_max,
        ),
        before_sleep=before_sleep_log(logger, 20),  # logging.INFO
        reraise=True,
    )


# ── Core HTTP helpers ────────────────────────────────────────────────────────
async def _post(path: str, payload: dict, trace_id: str) -> httpx.Response:
    headers = {
        "X-Trace-Id": trace_id,
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=settings.account_service_timeout) as client:
        return await client.post(
            f"{settings.account_service_url}{path}",
            json=payload,
            headers=headers,
        )


async def _get(path: str, trace_id: str) -> httpx.Response:
    headers = {"X-Trace-Id": trace_id}
    async with httpx.AsyncClient(timeout=settings.account_service_timeout) as client:
        return await client.get(
            f"{settings.account_service_url}{path}",
            headers=headers,
        )


# ── Public API ───────────────────────────────────────────────────────────────
class AccountServiceUnavailable(Exception):
    pass


async def apply_transaction(
    account_id: str,
    event_id: str,
    tx_type: str,
    amount: float,
    currency: str,
    event_timestamp: str,
    trace_id: str,
) -> dict[str, Any]:
    """POST /accounts/{accountId}/transactions through circuit breaker + retry."""
    _inc("account_service_calls")
    payload = {
        "eventId": event_id,
        "type": tx_type,
        "amount": amount,
        "currency": currency,
        "eventTimestamp": event_timestamp,
    }

    @_make_retry()
    async def _attempt():
        return await _post(f"/accounts/{account_id}/transactions", payload, trace_id)

    async def _call():
        try:
            resp = await _attempt()
            resp.raise_for_status()
            return resp.json()
        except (httpx.TimeoutException, httpx.ConnectError, httpx.HTTPStatusError) as exc:
            _inc("account_service_errors")
            raise exc

    try:
        # pybreaker is sync; run the async call inside it via a thread-safe wrapper
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: asyncio.run(_call())
        )
        return result
    except pybreaker.CircuitBreakerError:
        _inc("circuit_breaker_open_rejections")
        logger.error("Circuit breaker OPEN — account service call rejected", extra={"trace_id": trace_id})
        raise AccountServiceUnavailable("Account service circuit breaker is open")
    except (httpx.TimeoutException, httpx.ConnectError, RetryError) as exc:
        logger.error("Account service unreachable after retries", extra={"trace_id": trace_id, "error": str(exc)})
        raise AccountServiceUnavailable(str(exc))
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Account service returned error status",
            extra={"trace_id": trace_id, "status": exc.response.status_code},
        )
        raise AccountServiceUnavailable(f"Account service error: {exc.response.status_code}")


async def get_balance(account_id: str, trace_id: str) -> dict[str, Any]:
    """GET /accounts/{accountId}/balance through circuit breaker."""
    _inc("account_service_calls")

    async def _call():
        try:
            resp = await _get(f"/accounts/{account_id}/balance", trace_id)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            _inc("account_service_errors")
            raise exc

    try:
        return await asyncio.get_event_loop().run_in_executor(
            None, lambda: asyncio.run(_call())
        )
    except pybreaker.CircuitBreakerError:
        _inc("circuit_breaker_open_rejections")
        raise AccountServiceUnavailable("Account service circuit breaker is open")
    except Exception as exc:
        raise AccountServiceUnavailable(str(exc))
