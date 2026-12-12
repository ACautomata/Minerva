class DomainError(Exception):
    """A rejected request carrying one of the protocol's stable error codes.

    The code set is fixed by the spec (``input_too_large``, ``path_invalid``,
    ``build_not_found``, ...). The message is free text for humans; clients
    branch on ``code``. One type covers both snapshot validation and build
    operations so callers catch a single domain rejection.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"status": "error", "code": self.code, "message": self.message}
