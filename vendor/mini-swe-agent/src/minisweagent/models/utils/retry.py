"""Retry utility for model queries."""

import logging
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math

from tenacity import (
    Retrying,
    before_sleep_log,
    retry_if_exception,
    stop_after_attempt,
    stop_after_delay,
    wait_exponential,
)


def wait_retry_after(state):
    error = state.outcome.exception()
    headers = getattr(getattr(error, 'response', None), 'headers', {}) or {}
    value = headers.get('retry-after') or headers.get('Retry-After')
    if value is None:
        return wait_exponential(multiplier=1, min=4, max=60)(state)
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            raise error
    # A longer provider cooldown requires a new explicitly scheduled attempt,
    # not an early retry or an unbounded sleep inside an instance.
    if not math.isfinite(delay) or delay > 60:
        raise error
    return max(0, delay)



def transient_transport_error(error, abort_exceptions=()):
    if isinstance(error, tuple(abort_exceptions)):
        return False
    seen=set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        status=getattr(error, 'status_code', None)
        if status is not None:
            return status in (408, 429, 500, 502, 503, 504)
        if type(error).__name__ in ('APITimeoutError', 'APIConnectionError', 'ConnectTimeout', 'ReadTimeout', 'ConnectionError', 'TimeoutError'):
            return True
        error=error.__cause__ or error.__context__
    return False

def retry(*, logger: logging.Logger, abort_exceptions: list[type[Exception]]) -> Retrying:
    """Thin wrapper around tenacity.Retrying to make use of global config etc.

    Args:
        logger: Logger to use for reporting retries
        abort_exceptions: Exceptions to abort on.

    Returns:
        A tenacity.Retrying object.
    """
    # the attempt count alone does not bound wall-clock time. With
    # litellm's 600s request timeout, ten attempts of a hanging provider can
    # hold one step for ~2 hours - and because the agent's step/cost limits
    # are only checked between steps, nothing ever stops the instance. The
    # delay stop makes a step always come back.
    return Retrying(
        reraise=True,
        stop=(
            stop_after_attempt(int(os.getenv("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "10")))
            | stop_after_delay(float(os.getenv("MSWEA_MODEL_RETRY_STOP_AFTER_DELAY_S", "1800")))
        ),
        wait=wait_retry_after,
        before_sleep=before_sleep_log(logger, logging.WARNING),
        retry=retry_if_exception(lambda error: transient_transport_error(error, abort_exceptions)),
    )
