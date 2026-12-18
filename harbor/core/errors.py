from __future__ import annotations


class HarborError(Exception):
    """An expected failure with a stable code that callers map to HTTP status."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "status": self.status}

    @classmethod
    def from_dict(cls, error: dict) -> HarborError:
        return cls(
            str(error.get("code", "internal")), str(error.get("message", "")), int(error.get("status", 500))
        )


class NotFound(HarborError):
    def __init__(self, message: str):
        super().__init__("not_found", message, 404)


class Conflict(HarborError):
    def __init__(self, code: str, message: str):
        super().__init__(code, message, 409)


class Invalid(HarborError):
    def __init__(self, code: str, message: str):
        super().__init__(code, message, 422)


class Unavailable(HarborError):
    def __init__(self, code: str, message: str):
        super().__init__(code, message, 503)
