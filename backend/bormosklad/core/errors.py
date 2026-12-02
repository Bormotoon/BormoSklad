"""Core domain exception hierarchy for BormoSklad."""

from __future__ import annotations


class BormoSkladError(Exception):
    """Base error for all BormoSklad domain and infrastructure exceptions."""

    def __init__(self, message: str, *, code: int = 1000) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class InsufficientStockError(BormoSkladError):
    """Raised in STRICT_BLOCK stock_policy mode when stock would go negative."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=3001)


class ClosedPeriodError(BormoSkladError):
    """Raised when mutating or posting a document in a closed accounting period."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=3002)


class PermissionDeniedError(BormoSkladError):
    """Raised when an actor lacks RBAC/ABAC permission for the requested entity or action."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=1016)
