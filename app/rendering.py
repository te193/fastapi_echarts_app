"""Common Jinja environment for all dashboard routes."""
from pathlib import Path
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from dashboard_core.runtime import version
from . import label_update_policy, dashboard_update_policy

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals.update(
    label_update_policy=label_update_policy, dashboard_update_policy=dashboard_update_policy,
    release_version=version(),
)


class VersionedAssets(StaticFiles):
    """Only hash-qualified URLs may be cached across restarts."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return response
