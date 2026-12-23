"""Revenue jobs, their review queue, and export."""

import json
from datetime import date
from typing import Annotated, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile, status

from core import jobs, reviews
from core.errors import InvalidInputError
from models.enums import JobStatus
from models.jobs import FileNameInference, Job, JobException, JobFile, JobOutput, JobPatch, JobPreview
from models.reviews import ReviewApproval, ReviewDecisionResult, ReviewItem, ReviewNotMember

from ..deps import Conn, Runner, read_upload
from ..errors import PROBLEM_RESPONSES, problems

router = APIRouter(tags=["jobs"], responses=PROBLEM_RESPONSES)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/jobs", response_model=list[Job], summary="List jobs, newest first")
def list_jobs(
    conn: Conn,
    status_: Annotated[Optional[list[JobStatus]], Query(alias="status")] = None,
    has_pending_reviews: Optional[bool] = None,
    limit: Annotated[Optional[int], Query(ge=1, le=500)] = None,
    archived: Annotated[bool, Query(description="List only deleted jobs instead of the others.")] = False,
) -> list[Job]:
    return jobs.list_jobs(conn, statuses=status_, has_pending_reviews=has_pending_reviews, limit=limit,
                          archived=archived)


@router.post(
    "/jobs", responses=problems(404, 413), response_model=Job, status_code=status.HTTP_202_ACCEPTED,
    summary="Upload one or more supplier files for one month and start processing",
    description="Several files are combined into one job before processing. Returns immediately with the "
                "job in 'uploaded' status. Poll GET /jobs/{job_id} until status is completed, needs_review, "
                "or failed.",
)
def create_job(
    request: Request,
    response: Response,
    conn: Conn,
    runner: Runner,
    files: Annotated[list[UploadFile], File(
        description="Supplier remittance file(s) (.xlsx, .xls, .xlsm, .csv) for the same supplier and month. "
                    "Tier C suppliers take exactly one.",
    )],
    supplier_profile_id: Annotated[int, Form()],
    date_received: Annotated[date, Form()],
    timeframe: Annotated[Optional[str], Form(
        description='Written to "Pmt For (Time Frame)" on every Upload row: the quarter the payment represents. '
                    "Format XQYY: quarter and 2-digit year, e.g. 1Q26.",
    )] = None,
    manual_payment_id: Annotated[Optional[str], Form()] = None,
    manual_totals: Annotated[Optional[str], Form(
        description='Tier C only. JSON object of confirmed totals by manual_entry rule name, e.g. '
                    '{"Total Rebate": 1234.5}. Required when the supplier has manual_entry rules.',
    )] = None,
    sheets: Annotated[Optional[str], Form(
        description='JSON object of the tab to read per file name, e.g. {"March.xlsx": "Detail"}. Only needed '
                    "after a 422 whose `sheet_choices` lists workbooks where several tabs hold the supplier's "
                    "columns; otherwise the tab is found automatically.",
    )] = None,
    columns: Annotated[Optional[str], Form(
        description='JSON object, per file name, of the file\'s column header to read a field from, e.g. '
                    '{"March.xlsx": {"fee_amount": "Shareback Amount"}}. Only needed after a 422 whose '
                    "`column_choices` lists files with no column for the fee or the customer; they apply to "
                    "this job only unless `remember_columns` is set.",
    )] = None,
    remember_columns: Annotated[bool, Form(
        description="Also add `columns` to the supplier's column map, for later files.",
    )] = False,
    confirmed_fee_total: Annotated[Optional[float], Form(
        description="The `fee_total` of a 422 `fee_total_check`, to process the file although the fee read "
                    "through `columns` doesn't equal the deposit.",
    )] = None,
) -> Job:
    uploads = [(f.filename or "upload", read_upload(request, f)) for f in files]
    job = jobs.create_job(conn, supplier_profile_id, uploads, date_received,
                          _parse_manual_totals(manual_totals), timeframe, _parse_sheets(sheets),
                          _parse_columns(columns), remember_columns, confirmed_fee_total)
    runner.submit_job(job.id, (manual_payment_id or "").strip() or None)
    response.headers["Location"] = f"/api/jobs/{job.id}"
    return job


def _parse_manual_totals(raw: Optional[str]) -> Optional[dict[str, float]]:
    if not (raw or "").strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not all(
        isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) for k, v in parsed.items()
    ):
        raise InvalidInputError('manual_totals must be a JSON object of numbers, e.g. {"Total Rebate": 1234.5}.')
    return {k: float(v) for k, v in parsed.items()}


def _parse_sheets(raw: Optional[str]) -> Optional[dict[str, str]]:
    if not (raw or "").strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        raise InvalidInputError('sheets must be a JSON object of tab names by file name, e.g. {"March.xlsx": "Detail"}.')
    return parsed


def _parse_columns(raw: Optional[str]) -> Optional[dict[str, dict[str, str]]]:
    if not (raw or "").strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict) or not all(
        isinstance(name, str) and isinstance(picked, dict)
        and all(isinstance(f, str) and isinstance(h, str) for f, h in picked.items())
        for name, picked in parsed.items()
    ):
        raise InvalidInputError(
            'columns must be a JSON object of {field: column header} by file name, '
            'e.g. {"March.xlsx": {"fee_amount": "Shareback Amount"}}.')
    return parsed


@router.get("/file-name-inference", response_model=FileNameInference,
            summary="Guess supplier, date received and deposit amount from a file name")
def infer_file_name(conn: Conn, file_name: Annotated[str, Query(min_length=1)]) -> FileNameInference:
    return jobs.infer_from_filename(conn, file_name)


@router.get("/jobs/{job_id}", responses=problems(404), response_model=Job)
def get_job(conn: Conn, job_id: int) -> Job:
    return jobs.get_job(conn, job_id)


@router.patch("/jobs/{job_id}", responses=problems(404), response_model=Job,
              summary="Set the job's Salesforce Payment ID and/or its Upload column fill values")
def patch_job(conn: Conn, job_id: int, body: JobPatch) -> Job:
    job = jobs.get_job(conn, job_id)
    if body.column_fills is not None:
        job = jobs.set_column_fills(conn, job_id, body.column_fills)
    if body.payment_id is not None:
        job = jobs.set_payment_id(conn, job_id, body.payment_id)
    return job


@router.delete("/jobs/{job_id}", responses=problems(404, 409), response_model=Job,
               summary="Delete a job (soft delete)",
               description="The job is hidden from job lists but nothing is removed: its rows, outputs and "
                           "files stay, and POST /jobs/{job_id}/restoration brings it back. 409 while processing.")
def delete_job(conn: Conn, job_id: int) -> Job:
    return jobs.archive_job(conn, job_id)


@router.post("/jobs/{job_id}/restoration", responses=problems(404), response_model=Job,
             summary="Restore a deleted job")
def restore_job(conn: Conn, job_id: int) -> Job:
    return jobs.restore_job(conn, job_id)


@router.post("/jobs/{job_id}/confirmation", responses=problems(404, 409), response_model=Job,
             summary="Sign off a needs_review job that has no pending review items")
def confirm_job(conn: Conn, job_id: int) -> Job:
    return jobs.confirm_job(conn, job_id)


@router.get("/jobs/{job_id}/exceptions", responses=problems(404), response_model=list[JobException])
def list_exceptions(conn: Conn, job_id: int) -> list[JobException]:
    return jobs.list_exceptions(conn, job_id)


@router.get("/jobs/{job_id}/preview", responses=problems(404), response_model=JobPreview, summary="The four output tabs as rows")
def preview(conn: Conn, job_id: int) -> JobPreview:
    return jobs.get_preview(conn, job_id)


@router.get("/jobs/{job_id}/files", responses=problems(404), response_model=list[JobFile],
            summary="The source files combined in this job")
def list_files(conn: Conn, job_id: int) -> list[JobFile]:
    return jobs.list_job_files(conn, job_id)


@router.get("/jobs/{job_id}/outputs", responses=problems(404), response_model=list[JobOutput],
            summary="Stored output files of the job, newest first")
def list_outputs(conn: Conn, job_id: int) -> list[JobOutput]:
    return jobs.list_outputs(conn, job_id)


@router.post("/jobs/{job_id}/outputs", responses=problems(404, 409), response_model=list[JobOutput],
             status_code=status.HTTP_201_CREATED,
             summary="Write a new version of the processed and exceptions workbooks",
             description="Files are timestamped and never overwrite an earlier version. Processing writes the "
                         "first version; generate another after review decisions or sign-off.")
def create_outputs(conn: Conn, job_id: int) -> list[JobOutput]:
    return jobs.create_outputs(conn, job_id)


@router.get(
    "/jobs/{job_id}/outputs/{output_id}/content", response_class=Response, summary="Download a stored output file",
    responses={200: {"content": {XLSX: {"schema": {"type": "string", "format": "binary"}}},
                     "description": "XLSX"}, **problems(404)},
)
def download_output(conn: Conn, job_id: int, output_id: int) -> Response:
    file_name, content = jobs.read_output(conn, job_id, output_id)
    return Response(
        content, media_type=XLSX,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name)}"},
    )


@router.get("/jobs/{job_id}/review-items", responses=problems(404), response_model=list[ReviewItem],
            summary="Pending unmatched customers, highest fee first")
def list_review_items(conn: Conn, job_id: int) -> list[ReviewItem]:
    return reviews.list_pending_items(conn, job_id)


@router.post("/review-items/{item_id}/approval", responses=problems(404, 409), response_model=ReviewDecisionResult,
             summary="Match an unmatched customer to a member")
def approve(conn: Conn, item_id: int, body: ReviewApproval) -> ReviewDecisionResult:
    return reviews.approve(conn, item_id, body)


@router.post("/review-items/{item_id}/dismissal", responses=problems(404, 409), response_model=ReviewDecisionResult,
             summary="Leave a customer unmatched (it stays on the Unmatched tab)")
def dismiss(conn: Conn, item_id: int) -> ReviewDecisionResult:
    return reviews.dismiss(conn, item_id)


@router.post("/review-items/{item_id}/not-member", responses=problems(404, 409, 422), response_model=ReviewDecisionResult,
             summary="Mark the customer as not a member: its rows leave the review queue now and in later files")
def not_member(conn: Conn, item_id: int, body: ReviewNotMember) -> ReviewDecisionResult:
    return reviews.mark_not_member(conn, item_id, body)
