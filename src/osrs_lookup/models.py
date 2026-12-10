"""The result envelope shared by the CLI (``--json``) and the MCP tools (``structured_content``)."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from osrs_lookup.errors import GatewayError

SCHEMA_VERSION = 1


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool = Field(default=False)
    recovery: str | None = None
    reset_at: datetime | None = None


class Meta(BaseModel):
    cached: bool = False
    fetched_at: datetime | None = None
    upstream_requests: int = 0
    stale: bool = False
    degraded: bool = False


class Envelope(BaseModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    ok: bool = True
    data: Any = None
    error: ErrorBody | None = None
    meta: Meta = Field(default_factory=Meta)

    @classmethod
    def success(cls, data: Any, meta: Meta | None = None) -> "Envelope":
        return cls(ok=True, data=data, error=None, meta=meta or Meta())

    @classmethod
    def failure(cls, error: GatewayError, meta: Meta | None = None) -> "Envelope":
        return cls(
            ok=False,
            data=None,
            error=ErrorBody(
                code=error.code,
                message=error.message,
                retryable=error.retryable,
                recovery=error.recovery,
                reset_at=error.reset_at,
            ),
            meta=meta or Meta(),
        )


def iso_utc(epoch_seconds: float) -> datetime:
    return datetime.fromtimestamp(epoch_seconds, tz=UTC)
