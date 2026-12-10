"""Application exceptions (detailed design 3-2)."""


class AppError(Exception):
    """Base class for application exceptions."""

    error_code = "internal_error"


class InvalidArgumentError(AppError):
    """Invalid business input. Returned in the tool result with isError: true."""

    error_code = "invalid_argument"


class DataNotReadyError(AppError):
    """Data loading has not finished."""

    error_code = "not_ready"


class DataLoadError(AppError):
    """Data loading failed at startup. The process exits."""

    error_code = "data_load_failed"
