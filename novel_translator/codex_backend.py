from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import requests
from urllib3.exceptions import ReadTimeoutError

from .activity_log import log_activity
from .errors import AppError
from .failure_log import log_request_error
from .usage import record_llm_usage


CODEX_TIMEOUT_SECONDS = 300
CODEX_TIMEOUT_MESSAGE = "Codex request timed out."
CODEX_PREMATURE_RESPONSE_MESSAGE = "Codex request failed: Response ended prematurely"
CODEX_INCOMPLETE_STREAM_MESSAGE = "Codex response stream ended before completion."
CODEX_CONNECTION_LOST_MESSAGE = "Codex connection was lost:"
CODEX_OVERLOADED_MESSAGE = "Codex servers are overloaded:"
# Error codes Codex sends mid-stream when it is too busy to finish a response.
CODEX_OVERLOADED_CODES = frozenset({"server_is_overloaded", "slow_down"})
CODEX_RESPONSES_URL = "https://chatgpt.com/backend-api/codex/responses"
CODEX_INSTRUCTIONS = "Follow the developer instructions and return only the requested JSON."
FIXED_CODEX_MODELS: tuple[dict[str, Any], ...] = ()
# A request sent the moment a window resets can still be refused, so a wait
# for a known reset runs a little past it.
CODEX_LIMIT_RESET_GRACE_SECONDS = 15
# When neither the refusal nor the usage snapshot says when the limit resets,
# a wait probes again this often.
CODEX_LIMIT_RECHECK_SECONDS = 300
CODEX_LIMIT_WAIT_ABORTED_MESSAGE = "Bulk translation aborted."


class CodexUsageLimitError(AppError):
    """ChatGPT refused a request because a Codex usage window is used up."""

    def __init__(self, resets_at: float | None = None) -> None:
        super().__init__(usage_limit_message(resets_at), 429)
        self.resets_at = resets_at


def usage_limit_message(resets_at: float | None, now: float | None = None) -> str:
    if resets_at is None:
        return "Codex usage limit reached."
    now = time.time() if now is None else now
    remaining = max(0, int(resets_at - now))
    hours, minutes = divmod((remaining + 59) // 60, 60)
    wait = f"{hours}h {minutes}m" if hours else f"{minutes}m"
    when = time.strftime(
        "%a %H:%M" if remaining >= 20 * 3600 else "%H:%M", time.localtime(resets_at)
    )
    return f"Codex usage limit reached. It resets at {when} (in {wait})."


def usage_limit_error(response: Any) -> CodexUsageLimitError | None:
    """The usage-limit refusal in a failed response, with its reset time when given."""
    try:
        body = response.json()
    except Exception:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return usage_limit_from_error(error, getattr(response, "headers", None) or {})


def usage_limit_from_error(error: Any, headers: Any = None) -> CodexUsageLimitError | None:
    """A usage-limit error object, from a refused request or a failed stream event."""
    if not isinstance(error, dict) or "usage_limit_reached" not in {
        error.get("type"),
        error.get("code"),
    }:
        return None
    now = time.time()
    resets_at = number(error.get("resets_at"))
    if resets_at is None:
        resets_in = number(error.get("resets_in_seconds"))
        resets_at = now + resets_in if resets_in is not None else None
    if resets_at is None:
        resets_at = exhausted_window_reset_from_headers(headers or {}, now)
    return CodexUsageLimitError(resets_at)


def exhausted_window_reset_from_headers(headers: Any, now: float) -> float | None:
    resets = []
    for window in ("primary", "secondary"):
        used = number(headers.get(f"x-codex-{window}-used-percent"))
        if used is None or used < 100:
            continue
        reset_at = number(headers.get(f"x-codex-{window}-reset-at"))
        after = number(headers.get(f"x-codex-{window}-reset-after-seconds"))
        if reset_at is not None:
            resets.append(reset_at)
        elif after is not None:
            resets.append(now + after)
    return max(resets) if resets else None


def codex_network_error(exc: requests.RequestException) -> AppError:
    """The error for a Codex request that timed out or lost its connection.

    requests reports a read timeout while streaming as a ConnectionError that
    wraps urllib3's ReadTimeoutError, not as requests.Timeout.
    """
    cause = exc.args[0] if exc.args else None
    if isinstance(exc, requests.Timeout) or isinstance(cause, ReadTimeoutError):
        return AppError(CODEX_TIMEOUT_MESSAGE, 502)
    if isinstance(exc, (requests.ConnectionError, requests.exceptions.ChunkedEncodingError)):
        return AppError(f"{CODEX_CONNECTION_LOST_MESSAGE} {exc}", 502)
    return AppError(f"Codex request failed: {exc}", 502)


def number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class CodexLimitWaiter:
    """How a caller waits out a used-up usage window instead of failing."""

    should_abort: Callable[[], bool]
    # Called once a request has to wait, with the time it will be retried.
    on_wait: Callable[[float], None]
    # Called once the wait is over and the request is about to be retried.
    on_resume: Callable[[], None]


_limit_waiter: ContextVar[CodexLimitWaiter | None] = ContextVar("codex_limit_waiter", default=None)


@contextmanager
def wait_out_codex_usage_limit(
    should_abort: Callable[[], bool],
    on_wait: Callable[[float], None],
    on_resume: Callable[[], None],
) -> Iterator[None]:
    """Codex requests made inside this block wait for a usage reset and retry."""
    token = _limit_waiter.set(CodexLimitWaiter(should_abort, on_wait, on_resume))
    try:
        yield
    finally:
        _limit_waiter.reset(token)


class CodexResponsesAdapter:
    """Minimal direct Responses client using credentials managed by Codex."""

    def __init__(self, auth_path: Path | None = None, post: Any = requests.post) -> None:
        codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        self._auth_path = auth_path or codex_home / "auth.json"
        self._post = post

    def call(
        self,
        client: Any,
        model: str,
        messages: list[dict[str, str]],
        output_schema: dict[str, Any],
        cache_key: str = "",
        reasoning_effort: str = "none",
        fast_mode: bool = False,
    ) -> dict[str, Any]:
        client.account(refresh_token=True)
        token, account_id = self._credentials()
        payload = direct_responses_payload(
            model, messages, output_schema, cache_key, reasoning_effort, fast_mode
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "chatgpt-account-id": account_id,
            "originator": "novel-translator",
            "User-Agent": "NovelTranslator/experimental",
            "OpenAI-Beta": "responses=experimental",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        if cache_key:
            headers["session-id"] = cache_key
            headers["x-client-request-id"] = cache_key
        try:
            response = self._post(
                CODEX_RESPONSES_URL,
                headers=headers,
                json=payload,
                stream=True,
                timeout=CODEX_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise codex_network_error(exc) from exc

        if response.status_code == 429:
            limit_error = usage_limit_error(response)
            if limit_error is not None:
                raise limit_error
        if response.status_code >= 400:
            detail = response.text[:2000]
            raise AppError(
                f"Codex request failed: HTTP {response.status_code} {detail}", 502
            )
        try:
            return parse_codex_sse(response)
        except requests.RequestException as exc:
            # The stream is read after the request is sent, so a stall or a
            # dropped connection while the answer arrives surfaces here.
            raise codex_network_error(exc) from exc

    def _credentials(self) -> tuple[str, str]:
        try:
            auth = json.loads(self._auth_path.read_text(encoding="utf-8"))
            tokens = auth.get("tokens") or {}
            token = str(tokens.get("access_token") or "")
            account_id = str(tokens.get("account_id") or "")
        except (OSError, json.JSONDecodeError) as exc:
            raise AppError("Codex managed ChatGPT credentials are unavailable.", 401) from exc
        if not token or not account_id:
            raise AppError("Codex managed ChatGPT credentials are unavailable.", 401)
        return token, account_id


class CodexService:
    def __init__(self) -> None:
        self._codex: Any = None
        self._start_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._login_handle: Any = None
        self._login_status = "idle"
        self._login_error = ""
        self._models_cache: dict[str, Any] | None = None
        self._usage_cache: dict[str, Any] | None = None
        self._responses = CodexResponsesAdapter()
        # When requests waiting out a usage limit may try again; None while
        # no limit has been hit since the last successful request.
        self._limited_until: float | None = None
        # When that limit was hit. Only a request sent after it proves the
        # limit has lifted: concurrent requests sent before it can still
        # finish successfully.
        self._limited_since: float | None = None

    def _client(self) -> Any:
        with self._start_lock:
            if self._codex is None:
                try:
                    from openai_codex import Codex

                    self._codex = Codex()
                except Exception as exc:
                    raise AppError(f"Codex SDK could not start: {exc}", 502) from exc
            return self._codex

    def close(self) -> None:
        with self._start_lock:
            client = self._codex
            self._codex = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def auth_state(self) -> dict[str, Any]:
        try:
            response = self._client().account()
            root = response.account.root if response.account is not None else None
            signed_in = root is not None and getattr(root, "type", "") == "chatgpt"
            account = None
            if signed_in:
                plan = getattr(root, "plan_type", "")
                account = {
                    "email": str(getattr(root, "email", "")),
                    "plan": getattr(plan, "value", str(plan)),
                }
            with self._state_lock:
                status = "signed_in" if signed_in else self._login_status
                if status not in {"pending", "error"}:
                    status = "signed_in" if signed_in else "signed_out"
                error = self._login_error if status == "error" else ""
            return {
                "available": True,
                "signed_in": signed_in,
                "status": status,
                "account": account,
                "error": error,
            }
        except AppError as exc:
            return {
                "available": False,
                "signed_in": False,
                "status": "error",
                "account": None,
                "error": str(exc),
            }
        except Exception as exc:
            return {
                "available": True,
                "signed_in": False,
                "status": "error",
                "account": None,
                "error": f"Codex account status failed: {exc}",
            }

    def start_login(self, device_code: bool = False) -> dict[str, Any]:
        with self._state_lock:
            if self._login_status == "pending":
                raise AppError("ChatGPT sign-in is already pending.", 409)
        try:
            client = self._client()
            handle = client.login_chatgpt_device_code() if device_code else client.login_chatgpt()
        except Exception as exc:
            raise AppError(f"Could not start ChatGPT sign-in: {exc}", 502) from exc
        with self._state_lock:
            self._login_handle = handle
            self._login_status = "pending"
            self._login_error = ""
        threading.Thread(target=self._wait_for_login, args=(handle,), daemon=True).start()
        if device_code:
            return {
                "status": "pending",
                "verification_url": handle.verification_url,
                "user_code": handle.user_code,
            }
        return {"status": "pending", "auth_url": handle.auth_url}

    def _wait_for_login(self, handle: Any) -> None:
        try:
            result = handle.wait()
            if not result.success:
                raise RuntimeError(result.error or "ChatGPT sign-in failed.")
        except Exception as exc:
            with self._state_lock:
                self._login_status = "error"
                self._login_error = str(exc)
            return
        finally:
            with self._state_lock:
                if self._login_handle is handle:
                    self._login_handle = None
        with self._state_lock:
            self._login_status = "signed_in"
            self._login_error = ""
        for refresh in (self.models, self.usage):
            try:
                refresh(refresh=True)
            except Exception:
                pass

    def logout(self) -> dict[str, Any]:
        with self._state_lock:
            handle = self._login_handle
            self._login_handle = None
        if handle is not None:
            try:
                handle.cancel()
            except Exception:
                pass
        try:
            self._client().logout()
        except Exception as exc:
            raise AppError(f"ChatGPT sign-out failed: {exc}", 502) from exc
        with self._state_lock:
            self._login_status = "signed_out"
            self._login_error = ""
            self._models_cache = None
            self._usage_cache = None
        return self.auth_state()

    def models(self, refresh: bool = False) -> dict[str, Any]:
        with self._state_lock:
            cached = self._models_cache
        if cached is not None and not refresh:
            return dict(cached)
        try:
            state = self.auth_state()
            if not state["signed_in"]:
                raise AppError("Sign in with ChatGPT before loading Codex models.", 401)
            response = self._client().models()
            models = [
                {
                    "id": item.model,
                    "name": item.display_name,
                    "description": item.description,
                    "is_default": item.is_default,
                }
                for item in response.data
                if not item.hidden
            ]
            discovered_ids = {model["id"] for model in models}
            models.extend(
                dict(model) for model in FIXED_CODEX_MODELS if model["id"] not in discovered_ids
            )
            result = {
                "models": models,
                "fetched_at": int(time.time()),
                "stale": False,
                "error": "",
            }
            with self._state_lock:
                self._models_cache = result
            return dict(result)
        except Exception as exc:
            error = str(exc)
            if cached is not None:
                stale = {**cached, "stale": True, "error": error}
                with self._state_lock:
                    self._models_cache = stale
                return dict(stale)
            if isinstance(exc, AppError):
                raise
            raise AppError(f"Codex model refresh failed: {error}", 502) from exc

    def usage(self, refresh: bool = False) -> dict[str, Any]:
        with self._state_lock:
            cached = self._usage_cache
        if cached is not None and not refresh:
            return dict(cached)
        try:
            state = self.auth_state()
            if not state["signed_in"]:
                raise AppError("Sign in with ChatGPT before loading Codex usage.", 401)
            response = self._read_rate_limits()
            snapshot = response.rate_limits
            result = {
                "available": snapshot is not None,
                "fetched_at": int(time.time()),
                "stale": False,
                "error": "",
                "plan": enum_value(snapshot.plan_type) if snapshot else None,
                "limit_name": snapshot.limit_name if snapshot else None,
                "primary": rate_limit_window(snapshot.primary) if snapshot else None,
                "secondary": rate_limit_window(snapshot.secondary) if snapshot else None,
                "rate_limit_reached_type": (
                    enum_value(snapshot.rate_limit_reached_type) if snapshot else None
                ),
                "credits": (
                    snapshot.credits.model_dump(by_alias=True) if snapshot and snapshot.credits else None
                ),
                "individual_limit": (
                    snapshot.individual_limit.model_dump(by_alias=True)
                    if snapshot and snapshot.individual_limit
                    else None
                ),
            }
            with self._state_lock:
                self._usage_cache = result
            return dict(result)
        except Exception as exc:
            error = str(exc)
            if cached is not None:
                stale = {**cached, "stale": True, "error": error}
                with self._state_lock:
                    self._usage_cache = stale
                return dict(stale)
            if isinstance(exc, AppError):
                raise
            raise AppError(f"Codex usage refresh failed: {error}", 502) from exc

    def _exhausted_window_reset(self) -> float | None:
        """When the used-up usage window resets, from a fresh usage snapshot."""
        try:
            usage = self.usage(refresh=True)
        except Exception:
            return None
        resets = [
            float(window["resets_at"])
            for window in (usage.get("primary"), usage.get("secondary"))
            if window
            and window.get("resets_at")
            and (window.get("used_percent") or 0) >= 100
        ]
        return max(resets) if resets else None

    def _mark_limited(self, resets_at: float | None) -> None:
        now = time.time()
        until = (
            resets_at + CODEX_LIMIT_RESET_GRACE_SECONDS
            if resets_at is not None and resets_at > now
            else now + CODEX_LIMIT_RECHECK_SECONDS
        )
        with self._state_lock:
            self._limited_until = until
            self._limited_since = now

    def limited_until(self) -> float | None:
        with self._state_lock:
            until = self._limited_until
        return until if until is not None and until > time.time() else None

    def _wait_for_limit_reset(self, waiter: CodexLimitWaiter) -> None:
        """Hold a request until the usage limit it would hit should have reset.

        A request elsewhere that succeeds ends every wait early, so buying more
        credits, or a window resetting sooner than reported, resumes the queue.
        """
        waiting_until: float | None = None
        while True:
            until = self.limited_until()
            if until is None:
                break
            if waiter.should_abort():
                raise AppError(CODEX_LIMIT_WAIT_ABORTED_MESSAGE, 409)
            if until != waiting_until:
                if waiting_until is None:
                    log_activity("codex_limit_wait", resume_at=int(until))
                waiting_until = until
                waiter.on_wait(until)
            time.sleep(max(0.0, min(1.0, until - time.time())))
        if waiting_until is not None:
            log_activity("codex_limit_resume")
            waiter.on_resume()

    def _read_rate_limits(self) -> Any:
        # openai-codex 0.1.0b3 generates this official app-server response type,
        # but its high-level Codex wrapper does not expose the RPC yet.
        from openai_codex.generated.v2_all import GetAccountRateLimitsResponse

        return self._client()._client.request(
            "account/rateLimits/read",
            None,
            response_model=GetAccountRateLimitsResponse,
        )

    def call(
        self,
        model: str,
        messages: list[dict[str, str]],
        output_schema: dict[str, Any],
        cache_key: str = "",
        reasoning_effort: str = "none",
        fast_mode: bool = False,
    ) -> dict[str, Any]:
        model = model.strip()
        if not model:
            raise AppError("A Codex model must be selected.")
        state = self.auth_state()
        if not state["signed_in"]:
            raise AppError("Sign in with ChatGPT before using the Codex backend.", 401)
        catalog = self.models()
        if model not in {item["id"] for item in catalog["models"]}:
            raise AppError(
                f"Codex model '{model}' is unavailable. Refresh models and select another model.",
                409,
            )

        waiter = _limit_waiter.get()
        while True:
            if waiter is not None:
                self._wait_for_limit_reset(waiter)
            sent_at = time.time()
            try:
                response = self._responses.call(
                    self._client(),
                    model,
                    messages,
                    output_schema,
                    cache_key,
                    reasoning_effort,
                    fast_mode,
                )
            except CodexUsageLimitError as exc:
                error = exc if exc.resets_at is not None else CodexUsageLimitError(
                    self._exhausted_window_reset()
                )
                self._mark_limited(error.resets_at)
                log_request_error("codex_usage_limit", str(error), f"codex:{model}")
                if waiter is None:
                    raise error from exc
                continue
            except AppError as exc:
                log_request_error("codex_request_error", str(exc), f"codex:{model}")
                raise
            except Exception as exc:
                error = AppError(f"Codex request failed: {exc}", 502)
                log_request_error("codex_request_error", str(error), f"codex:{model}")
                raise error from exc
            break

        with self._state_lock:
            if self._limited_since is None or sent_at >= self._limited_since:
                self._limited_until = None
                self._limited_since = None
        record_llm_usage(f"codex:{model}", response)
        try:
            self.usage(refresh=True)
        except Exception:
            pass
        return response


def direct_responses_payload(
    model: str,
    messages: list[dict[str, str]],
    output_schema: dict[str, Any],
    cache_key: str = "",
    reasoning_effort: str = "none",
    fast_mode: bool = False,
) -> dict[str, Any]:
    if reasoning_effort not in {"none", "low", "medium", "high"}:
        raise AppError("Reasoning effort must be 'none', 'low', 'medium', or 'high'.")
    # System prompts go in as developer messages, not `instructions`: the ChatGPT
    # Codex backend only reuses its prompt cache across requests whose
    # `instructions` match exactly, but it caches a leading developer message
    # even when the messages after it change.
    input_items = []
    for index, message in enumerate(messages):
        role = str(message.get("role", "user"))
        content = str(message.get("content", ""))
        if role == "system":
            input_items.append(
                {
                    "role": "developer",
                    "content": [{"type": "input_text", "text": content}],
                }
            )
        elif role == "assistant":
            input_items.append(
                {
                    "type": "message",
                    "id": f"msg_novel_translator_{index}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": content,
                            "annotations": [],
                        }
                    ],
                }
            )
        else:
            input_items.append(
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": content}],
                }
            )
    payload = {
        "model": model,
        "store": False,
        "stream": True,
        "instructions": CODEX_INSTRUCTIONS,
        "input": input_items,
        "text": {
            "verbosity": "low",
            "format": {
                "type": "json_schema",
                "name": "novel_translator_output",
                "schema": output_schema,
                "strict": False,
            },
        },
        "include": ["reasoning.encrypted_content"],
        "reasoning": {"effort": reasoning_effort, "summary": "auto"},
    }
    if cache_key:
        payload["prompt_cache_key"] = cache_key
    if fast_mode:
        payload["service_tier"] = "priority"
    return payload


def parse_codex_sse(response: Any) -> dict[str, Any]:
    output: list[str] = []
    usage: dict[str, Any] = {}
    completed = False
    for line in response.iter_lines(decode_unicode=True):
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AppError("Codex returned an invalid response stream.", 502) from exc
        event_type = event.get("type")
        if event_type == "response.output_text.delta":
            output.append(str(event.get("delta", "")))
        elif event_type == "response.completed":
            completed = True
            usage = (event.get("response") or {}).get("usage") or {}
        elif event_type in {"error", "response.failed", "response.incomplete"}:
            # A stream already under way can be cut off by a used-up usage
            # window; that waits for the reset like a refused request.
            limit_error = usage_limit_from_error(codex_event_error_object(event))
            if limit_error is not None:
                raise limit_error
            if is_codex_overloaded_error(codex_event_error_object(event)):
                raise AppError(f"{CODEX_OVERLOADED_MESSAGE} {codex_event_error(event)}", 503)
            raise AppError(f"Codex request failed: {codex_event_error(event)}", 502)
    if not completed:
        raise AppError(CODEX_INCOMPLETE_STREAM_MESSAGE, 502)
    content = "".join(output)
    if not content:
        raise AppError("Codex returned no final response.", 502)
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "prompt_tokens_details": usage.get("input_tokens_details", {}),
            "completion_tokens_details": usage.get("output_tokens_details", {}),
            "cost": 0.0,
        },
    }


def codex_event_error_object(event: dict[str, Any]) -> Any:
    return event.get("error") or (event.get("response") or {}).get("error") or event


def is_codex_overloaded_error(error: Any) -> bool:
    """Whether a stream error says the servers are busy, not that the request is bad."""
    if not isinstance(error, dict):
        return "overloaded" in str(error).lower()
    codes = {str(error.get(key) or "") for key in ("code", "type")}
    return bool(codes & CODEX_OVERLOADED_CODES) or "overloaded" in str(
        error.get("message") or ""
    ).lower()


def codex_event_error(event: dict[str, Any]) -> str:
    error = codex_event_error_object(event)
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or error)
    return str(error)


def rate_limit_window(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "used_percent": value.used_percent,
        "remaining_percent": max(0, min(100, 100 - value.used_percent)),
        "window_duration_mins": value.window_duration_mins,
        "resets_at": value.resets_at,
    }


def enum_value(value: Any) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


_service = CodexService()


def codex_auth_state() -> dict[str, Any]:
    return _service.auth_state()


def start_codex_login(device_code: bool = False) -> dict[str, Any]:
    return _service.start_login(device_code=device_code)


def logout_codex() -> dict[str, Any]:
    return _service.logout()


def codex_models(refresh: bool = False) -> dict[str, Any]:
    return _service.models(refresh)


def codex_remaining_usage(refresh: bool = False) -> dict[str, Any]:
    return _service.usage(refresh)


def call_codex(
    model: str,
    messages: list[dict[str, str]],
    output_schema: dict[str, Any],
    cache_key: str = "",
    reasoning_effort: str = "none",
    fast_mode: bool = False,
) -> dict[str, Any]:
    return _service.call(
        model, messages, output_schema, cache_key, reasoning_effort, fast_mode
    )


def close_codex() -> None:
    _service.close()
