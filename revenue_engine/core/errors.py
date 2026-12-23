"""Domain errors raised by core/. The API layer maps them to HTTP problem responses."""


class CoreError(Exception):
    """Base class. `message` is safe to show to an end user."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFoundError(CoreError):
    pass


class ConflictError(CoreError):
    """The request is well-formed but clashes with current state (duplicate, in use, wrong status)."""


class InvalidInputError(CoreError):
    """Input that passed schema validation but is still unusable (e.g. an unreadable file)."""


class SheetChoiceRequiredError(InvalidInputError):
    """An uploaded workbook has several tabs that fit the supplier equally: the user has to pick one.

    files: [{"file_name", "sheets" (the visible tabs), "candidates" (the tabs that tie)}], one per such file.
    """

    def __init__(self, message: str, files: list[dict]):
        super().__init__(message)
        self.files = files


class ColumnChoiceRequiredError(InvalidInputError):
    """An uploaded file has no column the supplier's column map reads a required field from: the user
    has to match the file's columns (or upload another file).

    files: one per such file: {"file_name", "sheet" (the tab looked at), "sheets" (the visible tabs),
           "headers" (the file's column headers), "found" ({canonical field: header}), "missing"
           (groups of canonical fields; one field of each is needed), "expected" ({canonical field:
           the headers the supplier's column map reads it from})}.
    """

    def __init__(self, message: str, files: list[dict]):
        super().__init__(message)
        self.files = files


class FeeTotalConfirmationError(InvalidInputError):
    """The fee read through columns matched at upload doesn't add up to the deposit (or there is no
    deposit amount to hold it against): the user has to confirm the total.

    check: {"fee_total", "deposit_amount" (None: not in the file name), "row_count", "unreadable_amounts"}.
    """

    def __init__(self, message: str, check: dict):
        super().__init__(message)
        self.check = check
