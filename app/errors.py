"""Domain errors raised by services; mapped to HTTP status codes in app.main."""
from __future__ import annotations


class DomainError(Exception):
    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationError(DomainError):
    status_code = 400


class NotFoundError(DomainError):
    status_code = 404


class ConflictError(DomainError):
    """Request is valid but conflicts with current state (invalid transition, duplicate, ...)."""

    status_code = 409


class ConfirmationRequiredError(DomainError):
    """The action needs an explicit user acknowledgement (e.g. unverified source)."""

    status_code = 409

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code
