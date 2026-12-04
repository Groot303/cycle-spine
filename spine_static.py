"""Serve the checked-in Vite build through FastAPI."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


class SpineAssets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 206, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def mount_spine(app: FastAPI, dist: Path) -> None:
    app.mount("/spine/assets", SpineAssets(directory=dist / "assets", check_dir=False),
              name="spine-assets")

    @app.api_route("/spine", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/spine/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spine_index(path: str = ""):
        index = dist / "index.html"
        if path == "assets" or path.startswith("assets/") or not index.is_file():
            raise HTTPException(404, "Spine page not found")
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})
