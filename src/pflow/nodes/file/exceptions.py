"""File operation exceptions."""

from pflow.core.exceptions import PflowError


class NonRetriableError(PflowError):
    """Exception for errors that should not be retried.

    Use this for validation errors or conditions that will not
    change with retries (e.g., wrong file type, invalid parameters).
    """

    retriable = False


class NonRetriableFileNotFoundError(FileNotFoundError):
    """A file is missing, so a retry cannot make it appear."""

    retriable = False


class NonRetriableIsADirectoryError(IsADirectoryError):
    """A path is a directory where a file is required, so a retry cannot help."""

    retriable = False


class NonRetriableNotADirectoryError(NotADirectoryError):
    """A parent path component is not a directory, so a retry cannot help."""

    retriable = False
