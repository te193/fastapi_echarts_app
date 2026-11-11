"""Isolated preview routes; no mutation, export or procurement endpoint changes."""
import logging
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from urllib.parse import urlencode

from .services.replenishment_level_preview import preview_service

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get('/replenishment-level-preview', response_class=HTMLResponse)
def replenishment_level_preview_page(request: Request):
    params = dict(request.query_params)
    for old, new in [('country', 'site'), ('new_level', 'level')]:
        if old in params:
            params[new] = params.pop(old)
    for key in ('changed_only', 'urgent_zero_only'):
        params.pop(key, None)
    return RedirectResponse('/replenishment' + ('?' + urlencode(params) if params else ''))


@router.get('/api/replenishment-level-preview')
def api_replenishment_level_preview(
    snapshot_date: date | None = None,
    country: str = Query('all', max_length=64),
    store: str = Query('all', max_length=128),
    keyword: str = Query('', max_length=128),
    new_level: Literal['all', '紧急补货', '建议补货', '计划补货', '库存充足', '日销为0', '无法计算'] = 'all',
    changed_only: bool = False,
    urgent_zero_only: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    try:
        return preview_service.get_payload(
            snapshot_date=snapshot_date.isoformat() if snapshot_date else '',
            country=country, store=store, keyword=keyword, new_level=new_level,
            changed_only=changed_only, urgent_zero_only=urgent_zero_only,
            page=page, page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception('Replenishment level preview read failed')
        raise HTTPException(status_code=503, detail='读取补货快照失败，请稍后重试。原补货数据未修改。') from exc
