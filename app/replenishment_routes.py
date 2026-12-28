"""Replenishment pages, selected-batch reads and in-process export progress."""
from contextlib import contextmanager
from datetime import date
import logging
from threading import Lock
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from .rendering import templates
from .services.replenishment_layer_trial import trial_service as replenishment_service
from .services.replenishment_publication import StaleReplenishment
from .services.replenishment_workbook import build_replenishment_xlsx

router = APIRouter()


@router.get("/replenishment", response_class=HTMLResponse)
def replenishment_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "replenishment.html",
        {"page": "replenishment", "title": "补货计划"},
    )


@router.get("/api/replenishment")
def api_replenishment(
    snapshot_date: str = Query(default=""),
    level: str = Query(default="all"),
    category: str = Query(default="all"),
    site: str = Query(default="all"),
    store: str = Query(default="all"),
    keyword: str = Query(default=""),
    moq_status: str = Query(default="all"),
    category_period_days: int = Query(default=90),
    sort_field: str = Query(default=""),
    sort_dir: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=0, le=500, description="每页条数，0 表示当前筛选的全部记录"),
    decision_path: str = Query(default="all", pattern="^(all|B|C|302)$"),
) -> dict:
    return replenishment_service.get_payload(
        snapshot_date=snapshot_date,
        decision_path=decision_path,
        level=level,
        category=category,
        site=site,
        store=store,
        keyword=keyword,
        moq_status=moq_status,
        category_period_days=category_period_days,
        sort_field=sort_field,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


# Only live row counters are kept. A poll on another worker falls back to indeterminate UI.
_export_progress_lock = Lock()
_export_progress: dict[str, dict] = {}
_EXPORT_ID_PATTERN = "^[0-9a-f]{32}$"


@contextmanager
def _track_export(export_id: str | None):
    if not export_id:
        yield None
        return
    with _export_progress_lock:
        if export_id in _export_progress:
            raise HTTPException(status_code=409, detail="此导出任务正在进行，请等待完成。")
        _export_progress[export_id] = {"stage": "querying"}

    def report(stage, rows, total):
        with _export_progress_lock:
            _export_progress[export_id] = {"stage": stage, "rows": rows, "total": total}

    try:
        yield report
    finally:
        with _export_progress_lock:
            _export_progress.pop(export_id, None)


@router.get("/api/replenishment/export/progress")
async def api_replenishment_export_progress(
    response: Response, x_export_id: str = Header(pattern=_EXPORT_ID_PATTERN),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with _export_progress_lock:
        return _export_progress.get(x_export_id, {"stage": "unavailable"})


@router.get("/api/replenishment/export")
def api_replenishment_export(
    snapshot_date: str = Query(default=""),
    batch_id: str = "",
    level: str = Query(default="all"),
    category: str = Query(default="all"),
    category_period_days: int = Query(default=90),
    site: str = Query(default="all"),
    store: str = Query(default="all"),
    keyword: str = Query(default=""),
    moq_status: str = Query(default="all"),
    sort_field: str = Query(default=""),
    sort_dir: str = Query(default=""),
    decision_path: str = Query(default="all", pattern="^(all|B|C|302)$"),
    x_export_id: str | None = Header(default=None, pattern=_EXPORT_ID_PATTERN),
) -> StreamingResponse:
    with _track_export(x_export_id) as progress:
        failure = "无法读取补货明细，请稍后重试。"
        try:
            payload = replenishment_service.get_export_payload(
                snapshot_date=snapshot_date,
                **({"batch_id": batch_id} if batch_id else {}),
                decision_path=decision_path,
                level=level,
                category=category,
                category_period_days=category_period_days,
                site=site,
                store=store,
                keyword=keyword,
                moq_status=moq_status,
                sort_field=sort_field,
                sort_dir=sort_dir,
            )
            disabled_stores = replenishment_service.get_non_replenishment_stores()
            failure = "无法生成补货 Excel 文件，请稍后重试。"
            content = build_replenishment_xlsx(payload, disabled_stores, progress=progress)
        except (HTTPException, StaleReplenishment):
            raise
        except Exception as exc:
            logging.getLogger(__name__).exception("Replenishment export failed")
            raise HTTPException(status_code=500, detail=failure) from exc
    filename = f"replenishment_{payload.get('snapshot_date') or snapshot_date or date.today().isoformat()}.xlsx"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    if payload.get("batch_id"):
        headers["X-Replenishment-Batch"] = payload["batch_id"]
    headers["X-Export-Rows"] = str(len(payload["rows"]))
    headers["Cache-Control"] = "no-store"
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@router.get("/api/replenishment/country-metrics")
def api_replenishment_country_metrics(
    snapshot_date: str = Query(default=""),
    batch_id: str = "",
    site: str = Query(default=""),
    store: str = Query(default=""),
    msku: str = Query(default=""),
    period_days: int = Query(default=30),
    sort_field: str = Query(default=""),
    sort_dir: str = Query(default=""),
) -> dict:
    return replenishment_service.get_country_metrics(
        snapshot_date=snapshot_date,
        **({"batch_id": batch_id} if batch_id else {}),
        site=site,
        store=store,
        msku=msku,
        period_days=period_days,
        sort_field=sort_field,
        sort_dir=sort_dir,
    )


@router.get("/api/replenishment/level-flow")
def api_replenishment_level_flow(
    snapshot_date: str = Query(default=""),
    batch_id: str = "",
    level: str = Query(default="all"),
    flow_type: str = Query(default="all"),
    category: str = Query(default="all"),
    site: str = Query(default="all"),
    store: str = Query(default="all"),
    keyword: str = Query(default=""),
    category_period_days: int = Query(default=90),
) -> dict:
    return replenishment_service.get_level_flow(
        snapshot_date=snapshot_date,
        **({"batch_id": batch_id} if batch_id else {}),
        level=level,
        flow_type=flow_type,
        category=category,
        site=site,
        store=store,
        keyword=keyword,
        category_period_days=category_period_days,
    )
