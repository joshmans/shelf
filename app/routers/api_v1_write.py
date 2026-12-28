"""What a companion app needs on `/api/v1`: scan a barcode, lend and return.

For a companion app. Each route needs a write token (`can_write`) or a signed-in
editor. The work is done by the handlers the Scan page already uses; this module
only turns their answer into JSON, so the two cannot drift apart.
"""

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import require_role
from app.config import MEDIA_TYPES
from app.database import get_db
from app.features import require_feature
from app.routers import items, items_scan_modes
from app.row_ids import RowId

router = APIRouter(prefix="/api/v1", tags=["v1-write"])

SCAN_MODES = ("add", "wishlist", "lend", "return", "move", "lookup", "quick_rate")


class ScanResult(BaseModel):
    ok: bool
    status: str
    message: str | None
    item_id: int | None
    title: str | None
    authors: str | None
    media_type: str | None


class Named(BaseModel):
    id: int
    name: str


class BorrowerList(BaseModel):
    borrowers: list[Named]


class LocationList(BaseModel):
    locations: list[Named]


class TokenInfo(BaseModel):
    can_write: bool


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


class ScanRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    mode: str = "add"
    media_type: str = "book"
    location_id: int | None = Field(default=None, ge=1, le=2**53)
    borrower_id: int | None = Field(default=None, ge=1, le=2**53)


class BorrowerRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class LendRequest(BaseModel):
    borrower_id: int = Field(ge=1, le=2**53)


def _invalid(parameter: str) -> JSONResponse:
    return JSONResponse(
        {"error": "invalid_parameter", "parameter": parameter, "ok": False,
         "message": f"Invalid value: {parameter}"}, status_code=422)  # i18n: ok — API error for programs


def _scan_result(response) -> dict:
    """The scan card's context as JSON.

    A card from another template is a choice the web page has to make (several
    releases for one barcode, say): nothing was filed.
    """
    context = getattr(response, "context", None) or {}
    status = context.get("status")
    if response.template.name != "fragments/scan_result.html" or not status:
        return {"ok": False, "status": "needs_choice", "message": None,
                "item_id": None, "title": None, "authors": None, "media_type": None}
    message = context.get("message")
    return {
        "ok": status not in ("error", "not_found", "offline", "unavailable"),
        "status": status,
        "message": str(message) if message else None,
        "item_id": context.get("item_id"),
        "title": context.get("title"),
        "authors": context.get("authors"),
        "media_type": context.get("media_type"),
    }


@router.post("/scan", response_model=ScanResult, dependencies=[Depends(_no_store)])
async def scan(
    request: Request, body: ScanRequest,
    user=Depends(require_role("editor")),
    __=Depends(require_feature("api")),
):
    """Do what a scan on the Scan page does, and say what happened."""
    if body.mode not in SCAN_MODES:
        return _invalid("mode")
    if body.media_type not in MEDIA_TYPES:
        return _invalid("media_type")
    response = await items.scan_isbn(
        request, isbn=body.code, media_type=body.media_type,
        location_id=body.location_id, platform="", mode=body.mode,
        borrower_id=body.borrower_id, legacy_confirm_isbn13="",
        legacy_supplement="", tags="", reading_status="", audit_id="", _=user)
    return _scan_result(response)


def _live_item(item_id: int) -> dict | None:
    with get_db() as db:
        row = db.execute("SELECT * FROM items_live WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def _not_found() -> JSONResponse:
    return JSONResponse(
        {"error": "not_found", "ok": False, "message": "Item not found"}, status_code=404)  # i18n: ok — API error for programs


@router.post("/items/{item_id}/lend", response_model=ScanResult, dependencies=[Depends(_no_store)])
async def lend(
    request: Request, item_id: RowId, body: LendRequest,
    _=Depends(require_role("editor")),
    __=Depends(require_feature("api")),
    ___=Depends(require_feature("lending")),
):
    item = _live_item(item_id)
    if not item:
        return _not_found()
    templates = request.app.state.templates
    return _scan_result(items_scan_modes._scan_mode_lend(
        request, templates, item, body.borrower_id, item.get("isbn") or ""))


@router.post("/items/{item_id}/return", response_model=ScanResult, dependencies=[Depends(_no_store)])
async def give_back(
    request: Request, item_id: RowId,
    _=Depends(require_role("editor")),
    __=Depends(require_feature("api")),
    ___=Depends(require_feature("lending")),
):
    item = _live_item(item_id)
    if not item:
        return _not_found()
    templates = request.app.state.templates
    return _scan_result(items_scan_modes._scan_mode_return(
        request, templates, item, item.get("isbn") or ""))


@router.api_route("/borrowers", methods=["GET", "HEAD"], response_model=BorrowerList,
                  dependencies=[Depends(_no_store)])
async def borrowers(
    _=Depends(require_role("viewer")),
    __=Depends(require_feature("api")),
    ___=Depends(require_feature("lending")),
):
    with get_db() as db:
        rows = db.execute("SELECT id, name FROM borrowers_live ORDER BY name").fetchall()
    return {"borrowers": [dict(r) for r in rows]}


@router.api_route("/locations", methods=["GET", "HEAD"], response_model=LocationList,
                  dependencies=[Depends(_no_store)])
async def locations(
    _=Depends(require_role("viewer")),
    __=Depends(require_feature("api")),
):
    with get_db() as db:
        rows = db.execute("SELECT id, name FROM locations_live ORDER BY name").fetchall()
    return {"locations": [dict(r) for r in rows]}


@router.api_route("/token", methods=["GET", "HEAD"], response_model=TokenInfo,
                  dependencies=[Depends(_no_store)])
async def token_info(
    request: Request,
    _=Depends(require_role("viewer")),
    __=Depends(require_feature("api")),
):
    """Whether this credential may add and lend, so an app can say so at sign-in."""
    return {"can_write": request.state.user["role"] != "viewer"}
