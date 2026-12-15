"""A model quota failure must not be reported as a broken service.

Observed in production: Gemini returned ResourceExhausted (429, quota
exceeded) and the API turned it into a 500 "Explanation failed", which the
patient portal rendered as "Unable to generate an explanation right now."
Someone reading their own results could not tell "retry in an hour" from
"this is broken", so the reasonable response was to give up.
"""
import pytest

from apps.api.app.main import _is_rate_limited


class ResourceExhausted(Exception):
    """Stands in for google.api_core.exceptions.ResourceExhausted."""


class RateLimitError(Exception):
    """Stands in for openai.RateLimitError."""


# --- Must be classified as temporary --------------------------------------

@pytest.mark.parametrize("error", [
    ResourceExhausted(
        "429 You exceeded your current quota, please check your plan and "
        "billing details."
    ),
    RateLimitError("Rate limit reached for gpt-4 in organization org-xxx"),
    Exception("429 Too Many Requests"),
    Exception("ResourceExhausted: quota exceeded"),
    Exception("Request rate limit exceeded, retry after 30s"),
])
def test_quota_and_rate_limit_failures_are_temporary(error):
    assert _is_rate_limited(error) is True


def test_the_exact_production_error_is_classified():
    """Copied from the Railway log that prompted this."""
    error = ResourceExhausted(
        "429 You exceeded your current quota, please check your plan and "
        "billing details. For more information on this error, head to: "
        "https://aistudio.google.com/docs/rate-limits."
    )
    assert _is_rate_limited(error) is True


def test_classification_is_case_insensitive():
    assert _is_rate_limited(Exception("RESOURCEEXHAUSTED")) is True
    assert _is_rate_limited(Exception("Rate Limit Exceeded")) is True


def test_the_exception_type_alone_is_enough():
    """langchain re-raises the provider's type; the message may be empty."""
    assert _is_rate_limited(ResourceExhausted()) is True
    assert _is_rate_limited(RateLimitError()) is True


# --- Must NOT be classified as temporary ----------------------------------

@pytest.mark.parametrize("error", [
    ValueError("Invalid reading level"),
    KeyError("impression"),
    Exception("Connection reset by peer"),
    Exception("The model returned an empty response"),
    TimeoutError("Request timed out"),
])
def test_real_failures_are_not_dressed_up_as_temporary(error):
    """A genuine fault reported as "try again later" hides a real outage."""
    assert _is_rate_limited(error) is False
