"""Small helpers for field-level API errors.

The panel shows each message next to the matching form field.
"""

from __future__ import annotations

from fastapi.responses import JSONResponse


def field_error(status_code: int, field: str, message: str) -> JSONResponse:
    """Return one field error in the shape the panel reads."""
    return JSONResponse(status_code=status_code, content={"errors": {field: message}})


def field_errors(status_code: int, errors: dict[str, str]) -> JSONResponse:
    """Return several field errors at once."""
    return JSONResponse(status_code=status_code, content={"errors": errors})


def required_errors(errors: dict[str, str | None]) -> dict[str, str]:
    """Keep only the fields that have a message."""
    return {name: message for name, message in errors.items() if message}


__all__ = ["field_error", "field_errors", "required_errors"]
