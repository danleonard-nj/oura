"""The network address behind the current request, for audit records."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class CallerAddress:
    # The connecting peer, which behind the ingress is the ingress itself.
    remote_addr: str | None = None
    # X-Forwarded-For as received. A client can supply its own leading entries.
    forwarded_for: str | None = None


_caller_address: ContextVar[CallerAddress] = ContextVar("caller_address", default=CallerAddress())


def set_caller_address(value: CallerAddress) -> None:
    _caller_address.set(value)


def get_caller_address() -> CallerAddress:
    return _caller_address.get()
