"""Fixed, non-sensitive feedback for Quote analysis failures."""
from __future__ import annotations

import anthropic
import httpx

from app.analysis_schema import AnalysisResponseError
from app.api_retry import IncompleteResponseError, ModelUnavailableError


_MESSAGES = {
    "Q-TIMEOUT": "Quote analysis took too long. Try analyzing this same quote again.",
    "Q-UNAVAILABLE": "The quote reader isn't available on this app. Give the code below to your app administrator.",
    "Q-BUSY": "The quote reader is busy. Try analyzing this same quote again in a few minutes.",
    "Q-CONNECTION": "The app could not connect to the quote reader. Try again later, or give the code below to your app administrator.",
    "Q-RESPONSE": "The quote reader did not return usable purchase order details. You can try analyzing this same quote again.",
    "Q-ANALYSIS": "The quote could not be analyzed. Try again, or give the code below to your app administrator.",
}


def failure_code(error: Exception) -> str:
    """Classify known exceptions without reading messages, payloads or headers."""
    if isinstance(error, (TimeoutError, anthropic.APITimeoutError, httpx.TimeoutException)):
        return "Q-TIMEOUT"
    if isinstance(error, ModelUnavailableError):
        return "Q-UNAVAILABLE"
    if isinstance(error, anthropic.APIStatusError):
        status = error.status_code
        if status in (401, 403, 404):
            return "Q-UNAVAILABLE"
        if status == 429:
            return "Q-BUSY"
        if 500 <= status < 600:
            return "Q-CONNECTION"
    if isinstance(error, (anthropic.APIConnectionError, httpx.TransportError)):
        return "Q-CONNECTION"
    if isinstance(error, (IncompleteResponseError, AnalysisResponseError)):
        return "Q-RESPONSE"
    return "Q-ANALYSIS"


def feedback(code: str, source: str) -> tuple[str, str]:
    """Render only approved strings and never mistake a saved input for an error."""
    kept = {
        "upload": "Your upload is still here. No need to upload it again.",
        "paste": "Your pasted text is still here. No need to paste it again.",
    }.get(source, "The current quote has not been submitted.")
    if code == "Q-SAVED":
        return "This saved quote still needs analysis before you can continue.", kept
    safe_code = code if code in _MESSAGES else "Q-ANALYSIS"
    return _MESSAGES[safe_code], f"{kept} Reference: {safe_code}."
