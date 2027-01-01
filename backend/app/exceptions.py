"""Application exceptions and FastAPI error handlers."""

from __future__ import annotations

import logging
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import request_id_ctx

logger = logging.getLogger("worklog.exceptions")


class AppError(Exception):
    """Structured domain/application exception mapped to PRD error codes."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail


class SyncBusy(AppError):
    """The synchronization mutex refused entry before the mutation began."""


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified exception handlers on FastAPI app."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.code,
                "message": exc.message,
                "detail": exc.detail,
                "request_id": request_id_ctx.get(),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "code": "E-3001",
                "message": "请求参数校验失败",
                "fields": [".".join(map(str, item["loc"])) for item in exc.errors()[:5]],
                "detail": str([{"loc": item["loc"], "type": item["type"]} for item in exc.errors()]),
                "request_id": request_id_ctx.get(),
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "code": "E-5000",
                "message": "服务器内部错误",
                "detail": str(exc),
                "request_id": request_id_ctx.get(),
            },
        )
