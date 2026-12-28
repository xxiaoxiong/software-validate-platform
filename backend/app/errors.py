from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("app.api.errors")


class ApiError(Exception):
    """统一业务错误：error_code / message / details / request_id。"""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        status_code: int = 400,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def _payload(request: Request, error_code: str, message: str, details: Any) -> dict:
    return {
        "error_code": error_code,
        "message": message,
        "details": details or {},
        "request_id": getattr(request.state, "request_id", ""),
    }


def _headers(request: Request) -> dict[str, str]:
    # Exception 500 处理器位于外层 ServerErrorMiddleware，内层中间件的响应头赋值不会作用于它，必须在此补齐
    headers: dict[str, str] = {}
    req_id = getattr(request.state, "request_id", "")
    tr_id = getattr(request.state, "trace_id", "")
    if req_id:
        headers["X-Request-ID"] = req_id
    if tr_id:
        headers["X-Trace-ID"] = tr_id
    return headers


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(request, exc.error_code, exc.message, exc.details),
            headers=_headers(request),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{key: error[key] for key in ("loc", "type", "msg")} for error in exc.errors()]
        return JSONResponse(
            status_code=422,
            content=_payload(request, "VALIDATION_ERROR", "请求参数校验失败", details),
            headers=_headers(request),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "CONFLICT",
            429: "TOO_MANY_REQUESTS",
        }.get(exc.status_code, f"HTTP_{exc.status_code}")
        return JSONResponse(
            status_code=exc.status_code,
            content=_payload(request, code, str(exc.detail), {}),
            headers=_headers(request),
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "http.unhandled_exception",
            exc_info=True,
            extra={"error_code": "INTERNAL_ERROR", "path": request.url.path[:200], "method": request.method},
        )
        return JSONResponse(
            status_code=500,
            content=_payload(request, "INTERNAL_ERROR", "服务内部错误；请凭 request_id 查看诊断或导出诊断包", {}),
            headers=_headers(request),
        )
