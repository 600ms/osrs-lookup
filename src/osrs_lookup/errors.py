"""Error types and the exit codes they map to.

Terminal errors stay terminal: ``rate_limited`` and ``budget_exhausted`` carry a recovery
condition and never report themselves as retryable.
"""

from collections.abc import Mapping
from datetime import UTC, datetime

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_RATE_LIMITED = 3
EXIT_BUDGET_EXHAUSTED = 4
EXIT_UPSTREAM_ERROR = 5
EXIT_BUCKET_UNAVAILABLE = 6

CODE_USAGE = "usage_error"
CODE_CONFIG = "config_error"
CODE_RATE_LIMITED = "rate_limited"
CODE_BUDGET_EXHAUSTED = "budget_exhausted"
CODE_UPSTREAM = "upstream_error"
CODE_BUCKET_UNAVAILABLE = "bucket_unavailable"

EXIT_CODES: Mapping[str, int] = {
    CODE_USAGE: EXIT_USAGE,
    CODE_CONFIG: EXIT_USAGE,
    CODE_RATE_LIMITED: EXIT_RATE_LIMITED,
    CODE_BUDGET_EXHAUSTED: EXIT_BUDGET_EXHAUSTED,
    CODE_UPSTREAM: EXIT_UPSTREAM_ERROR,
    CODE_BUCKET_UNAVAILABLE: EXIT_BUCKET_UNAVAILABLE,
}

TERMINAL_CODES = frozenset({CODE_RATE_LIMITED, CODE_BUDGET_EXHAUSTED})


class GatewayError(Exception):
    """Base class for every error the gateway reports to a caller."""

    code = CODE_UPSTREAM

    def __init__(
        self,
        message: str,
        *,
        recovery: str | None = None,
        reset_at: datetime | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.recovery = recovery
        self.reset_at = reset_at

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.code]

    @property
    def retryable(self) -> bool:
        return self.code not in TERMINAL_CODES


class UsageError(GatewayError):
    code = CODE_USAGE


class ConfigError(GatewayError):
    code = CODE_CONFIG


class RateLimitedError(GatewayError):
    """The upstream asked us to stop. Retrying is not allowed until the stated time."""

    code = CODE_RATE_LIMITED


class BudgetExhaustedError(GatewayError):
    """The rolling request budget is spent. Recovery is to wait for the window to reset."""

    code = CODE_BUDGET_EXHAUSTED


class UpstreamError(GatewayError):
    code = CODE_UPSTREAM


class BucketUnavailableError(GatewayError):
    """The structured table API could not answer, and no fallback applies."""

    code = CODE_BUCKET_UNAVAILABLE


def utc_now() -> datetime:
    return datetime.now(UTC)
