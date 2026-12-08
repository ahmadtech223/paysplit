from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse


class PaySplitError(Exception):
    """Base domain exception for PaySplit."""

    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST, code: str = "BAD_REQUEST"):
        self.message = message
        self.status_code = status_code
        self.code = code
        super().__init__(message)


class AuthenticationError(PaySplitError):
    def __init__(self, message: str = "Could not validate credentials", code: str = "UNAUTHORIZED"):
        super().__init__(message=message, status_code=status.HTTP_401_UNAUTHORIZED, code=code)


class AuthorizationError(PaySplitError):
    def __init__(self, message: str = "Operation not permitted", code: str = "FORBIDDEN"):
        super().__init__(message=message, status_code=status.HTTP_403_FORBIDDEN, code=code)


class NotFoundError(PaySplitError):
    def __init__(self, message: str = "Resource not found", code: str = "NOT_FOUND"):
        super().__init__(message=message, status_code=status.HTTP_404_NOT_FOUND, code=code)


class ConflictError(PaySplitError):
    def __init__(self, message: str = "Resource conflict", code: str = "CONFLICT"):
        super().__init__(message=message, status_code=status.HTTP_409_CONFLICT, code=code)


class ValidationDomainError(PaySplitError):
    def __init__(self, message: str = "Domain validation error", code: str = "VALIDATION_ERROR"):
        super().__init__(message=message, status_code=422, code=code)


class LedgerInvariantError(PaySplitError):
    def __init__(self, message: str = "Ledger invariant violation", code: str = "LEDGER_INVARIANT_ERROR"):
        super().__init__(message=message, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, code=code)


async def paysplit_exception_handler(_request: Request, exc: PaySplitError) -> JSONResponse:
    """Convert domain PaySplitError exceptions into structured JSON responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
            }
        },
    )


async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    """Normalize FastAPI HTTPException responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": exc.detail,
            }
        },
    )
