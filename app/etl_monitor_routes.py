"""The dashboard is a read-only observer. Reruns remain local, guarded operator actions."""
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse

from .rendering import templates
from .services.etl_monitor import Monitor

router = APIRouter()
monitor = Monitor()


@router.get("/etl-monitor", response_class=HTMLResponse)
def monitor_page(request: Request):
    return templates.TemplateResponse(request, "etl_monitor.html", {"page": "etl_monitor", "title": "ETL 运行监控"})


@router.get("/api/etl-monitor")
def monitor_report(response: Response, run_stamp: str = Query(default="", pattern=r"^(?:[0-9]{8}_[0-9]{6})?$")):
    response.headers["Cache-Control"] = "no-store"
    try:
        return monitor.read(run_stamp)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="未找到该运行批次") from exc
