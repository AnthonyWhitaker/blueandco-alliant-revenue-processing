"""RFC 7807 problem-details responses for every error the API returns."""

import logging
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.errors import (
    ColumnChoiceRequiredError, ConflictError, CoreError, FeeTotalConfirmationError, InvalidInputError,
    NotFoundError, SheetChoiceRequiredError,
)
from models.enums import CanonicalField

log = logging.getLogger("api.errors")

PROBLEM_MEDIA_TYPE = "application/problem+json"

_CORE_STATUS: dict[type[CoreError], int] = {
    NotFoundError: 404,
    ConflictError: 409,
    InvalidInputError: 422,
}
_TITLES = {
    400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
    413: "Payload Too Large", 422: "Unprocessable Content", 500: "Internal Server Error",
    503: "Service Unavailable",
}


class FieldError(BaseModel):
    loc: list[str]
    msg: str
    type: str


class SheetChoice(BaseModel):
    """An uploaded workbook whose tab the user has to choose (POST /jobs, form field `sheets`)."""

    file_name: str
    sheets: list[str]          # the workbook's visible tabs, in tab order
    candidates: list[str]      # the tabs that hold the supplier's columns equally well


class ColumnChoice(BaseModel):
    """An uploaded file with no column for a required field: the user matches its columns
    (POST /jobs, form field `columns`) or uploads another file."""

    file_name: str
    sheet: Optional[str] = None                 # the tab looked at (absent for a CSV)
    sheets: list[str]                           # the workbook's visible tabs, in tab order
    headers: list[str]                          # the file's column headers
    found: dict[str, str]                       # canonical field -> the header it is read from
    missing: list[list[CanonicalField]]         # groups of fields with no column; one field of each is needed
    expected: dict[str, list[str]]              # canonical field -> headers the supplier's column map reads it from


class FeeTotalCheck(BaseModel):
    """The fee total read through columns matched at upload, to be confirmed (POST /jobs, form field
    `confirmed_fee_total`) because it doesn't equal the deposit."""

    fee_total: float
    deposit_amount: Optional[float] = None      # from the first file's name; absent when it has none
    row_count: int
    unreadable_amounts: int                     # fee values that are not numbers (left out of the total)


class Problem(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: Optional[str] = None
    instance: Optional[str] = None
    errors: Optional[list[FieldError]] = None
    sheet_choices: Optional[list[SheetChoice]] = None
    column_choices: Optional[list[ColumnChoice]] = None
    fee_total_check: Optional[FeeTotalCheck] = None


def problems(*statuses: int) -> dict[int | str, dict]:
    """OpenAPI `responses` entries documenting the problem-details error shape."""
    return {s: {"model": Problem, "description": _TITLES[s]} for s in statuses}


# Router-level default: any route with parameters or a body can fail validation.
PROBLEM_RESPONSES = problems(422)


def problem_response(status: int, detail: Optional[str], request: Request,
                     errors: Optional[list[FieldError]] = None,
                     sheet_choices: Optional[list[SheetChoice]] = None,
                     column_choices: Optional[list[ColumnChoice]] = None,
                     fee_total_check: Optional[FeeTotalCheck] = None) -> JSONResponse:
    if status != 500:
        # Rejected requests (a refused upload, say) otherwise leave only a status code in the access log.
        log.warning("%s %s rejected with %s: %s", request.method, request.url.path, status,
                    detail if not errors else "; ".join(f"{'.'.join(e.loc)}: {e.msg}" for e in errors))
    body = Problem(title=_TITLES.get(status, "Error"), status=status, detail=detail,
                   instance=request.url.path, errors=errors, sheet_choices=sheet_choices,
                   column_choices=column_choices, fee_total_check=fee_total_check)
    return JSONResponse(body.model_dump(exclude_none=True), status_code=status, media_type=PROBLEM_MEDIA_TYPE)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(CoreError)
    async def _core(request: Request, exc: CoreError) -> JSONResponse:
        status = next((s for cls, s in _CORE_STATUS.items() if isinstance(exc, cls)), 400)
        choices = ([SheetChoice(**f) for f in exc.files] if isinstance(exc, SheetChoiceRequiredError) else None)
        columns = ([ColumnChoice(**f) for f in exc.files] if isinstance(exc, ColumnChoiceRequiredError) else None)
        total = FeeTotalCheck(**exc.check) if isinstance(exc, FeeTotalConfirmationError) else None
        return problem_response(status, exc.message, request, sheet_choices=choices, column_choices=columns,
                                fee_total_check=total)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            FieldError(loc=[str(p) for p in e["loc"]], msg=str(e["msg"]).removeprefix("Value error, "), type=e["type"])
            for e in exc.errors()
        ]
        return problem_response(422, "The request did not pass validation.", request, errors)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return problem_response(exc.status_code, str(exc.detail) if exc.detail else None, request)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return problem_response(500, "An unexpected error occurred.", request)


def use_problem_media_type(openapi: dict) -> dict:
    """Error responses are served as application/problem+json; make the schema say so."""
    for path in openapi.get("paths", {}).values():
        for op in path.values():
            for status, resp in op.get("responses", {}).items():
                content = resp.get("content", {})
                if status[0] in "45" and "application/json" in content:
                    content[PROBLEM_MEDIA_TYPE] = content.pop("application/json")
    return openapi
