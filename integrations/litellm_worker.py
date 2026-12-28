"""One SDK invocation. The parent controls process lifetime and pipe sizes."""
import contextlib
import json
import logging
import os
import sys


def failure(exc):
    status = getattr(exc, "status_code", None)
    headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
    try:
        delay = float(headers.get("retry-after", headers.get("Retry-After")))
    except (TypeError, ValueError):
        delay = None
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    if "invalid api key" in message or "api_key_invalid" in message or "invalid_api_key" in message or "api key not valid" in message:
        kind = "invalid_api_key"
    elif status == 401 or "authentication" in name:
        kind = "authentication"
    elif status == 403 or "permissiondenied" in name:
        kind = "permission_denied"
    elif status == 404 or "notfound" in name or "model_not_found" in message:
        kind = "unsupported_model"
    elif any(s in message for s in ("insufficient_quota", "quota_exhausted", "perday", "daily quota", "billing_hard_limit")):
        kind = "quota_exhausted"
    elif status == 429 or "ratelimit" in name:
        kind = "rate_limit"
    elif "timeout" in name or status in (408, 504):
        kind = "timeout"
    elif "contextwindow" in name or "context_length" in message:
        kind = "context_limit"
    elif "contentpolicy" in name:
        kind = "refusal"
    elif "schema" in message:
        kind = "invalid_schema"
    elif "unsupportedparam" in name or "unsupported parameter" in message:
        kind = "unsupported_parameter"
    elif "connection" in name or isinstance(exc, OSError):
        kind = "transport"
    elif "serviceunavailable" in name or isinstance(status, int) and status >= 500:
        kind = "provider_unavailable"
    elif isinstance(exc, ImportError):
        kind = "unsupported_config"
    elif isinstance(status, int) and 400 <= status < 500:
        kind = "permanent_error"
    else:
        kind = "unknown_error"
    return dict(error=kind, status=status if isinstance(status, int) else None,
                retry_after=delay if delay is not None and 0 <= delay <= 31536000 else None)


def invoke(sdk, params):
    try:
        result = sdk.completion(**params)
        if hasattr(result, "model_dump"):
            result = result.model_dump()
        choice = (result.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        return dict(content=msg.get("content"), refusal=bool(msg.get("refusal")), model=result.get("model"),
                    id=result.get("id"), finish=choice.get("finish_reason"), usage=result.get("usage"))
    except Exception as exc:
        return failure(exc)


def main():
    params = json.load(sys.stdin.buffer)
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            import litellm
            litellm.suppress_debug_info = True
            litellm.turn_off_message_logging = True
            litellm.set_verbose = False
            litellm.drop_params = False
            litellm.num_retries = 0
            for field in ("callbacks", "input_callback", "success_callback", "failure_callback"):
                setattr(litellm, field, [])
            result = invoke(litellm, params)
        except Exception as exc:
            result = failure(exc)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
