"""Operator-only sponsorship administration.

The surface is closed unless an operator supplies LTD_ADMIN_TOKEN. Sponsor
placement can only be published after a verified payment and an explicit
operator approval; the token is never stored in the database or in a page.
"""

import hmac
import json
import os
import re
from datetime import UTC, date, datetime, time
from hashlib import sha256
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from . import sponsorship, sponsors, store as db
from .sponsorship import same_origin

admin = APIRouter(prefix="/admin", include_in_schema=False)
SESSION_MESSAGE = b"ltd-admin-session-v1"
SESSION_SECONDS = 8 * 3600
MAX_FORM_BYTES = 64 * 1024
MAX_LOGO_BODY = 512 * 1024


def admin_token():
    value = os.environ.get("LTD_ADMIN_TOKEN", "")
    return value if len(value) >= 32 else ""


def session_value(key, expires=None):
    expires = int(db.timestamp()) + SESSION_SECONDS if expires is None else expires
    signature = hmac.new(key.encode("utf-8"), SESSION_MESSAGE + str(expires).encode("ascii"), sha256).hexdigest()
    return f"{expires}.{signature}"


def authorized(request):
    key = admin_token()
    if not key:
        return False
    cookie = request.cookies.get("ltd_admin", "")
    if not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", cookie):
        return False
    expires = int(cookie.split(".", 1)[0])
    return expires > db.timestamp() and hmac.compare_digest(cookie, session_value(key, expires))


async def form(request):
    try:
        return sponsorship.parse_form(await sponsorship.form_body(request, MAX_FORM_BYTES), MAX_FORM_BYTES)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def page(request, **data):
    config = request.app.state.sponsorship
    store = request.app.state.store
    with store.engine.connect() as conn:
        sponsor_rows = list(conn.execute(db.sponsors.select()
                                         .order_by(db.sponsors.c.status, db.sponsors.c.priority)).mappings())
        payment_rows = list(conn.execute(db.sponsor_payments.select()
                                         .order_by(db.sponsor_payments.c.created.desc()).limit(200)).mappings())
    return HTMLResponse(request.app.state.templates.get_template("admin.html").render(
        path=request.url.path, config=config, github=config.github if config else "",
        tiers=config.ordered_tiers() if config else [], sponsors=sponsor_rows, payments=payment_rows,
        problems=sponsorship.configuration_problems(config),
        enabled=bool(admin_token()), **data))


def back(request, notice=None, error=None, anchor=""):
    query = {}
    if notice:
        query["notice"] = notice
    if error:
        query["error"] = error
    suffix = ("?" + urlencode(query)) if query else ""
    return RedirectResponse("/admin" + suffix + anchor, status_code=303)


@admin.get("", response_class=HTMLResponse)
@admin.get("/", response_class=HTMLResponse)
def index(request: Request):
    if not admin_token():
        return HTMLResponse(request.app.state.templates.get_template("admin.html").render(
            path=request.url.path, disabled=True, problems=["LTD_ADMIN_TOKEN is not set."]), status_code=503)
    if not authorized(request):
        return HTMLResponse(request.app.state.templates.get_template("admin.html").render(
            path=request.url.path, login=True, error=request.query_params.get("error")), status_code=401)
    return page(request, notice=request.query_params.get("notice"), error=request.query_params.get("error"))


@admin.post("/session")
async def login(request: Request):
    key = admin_token()
    if not key:
        return RedirectResponse("/admin?error=disabled", status_code=303)
    if not same_origin(request):
        return RedirectResponse("/admin?error=origin", status_code=303)
    source = request.client.host if request.client else "unknown"
    if not db.consume_rate(request.app.state.store, "admin-login:" + source, 8, 3600):
        return RedirectResponse("/admin?error=throttled", status_code=303)
    fields = await form(request)
    candidate = fields.get("token", "")
    if not hmac.compare_digest(sha256(candidate.encode("utf-8")).digest(), sha256(key.encode("utf-8")).digest()):
        return RedirectResponse("/admin?error=credential", status_code=303)
    response = RedirectResponse("/admin", status_code=303)
    secure = (request.app.state.public_url or "").startswith("https://")
    response.set_cookie("ltd_admin", session_value(key), httponly=True, samesite="strict",
                        secure=secure, path="/admin", max_age=SESSION_SECONDS)
    return response


@admin.post("/session/delete")
async def logout(request: Request):
    if not same_origin(request):
        return RedirectResponse("/admin?error=origin", status_code=303)
    response = RedirectResponse("/admin", status_code=303)
    response.delete_cookie("ltd_admin", path="/admin")
    return response


def guard(request):
    """Common gate for every mutating route."""
    if not authorized(request):
        return RedirectResponse("/admin?error=session", status_code=303)
    if not same_origin(request):
        return RedirectResponse("/admin?error=origin", status_code=303)
    return None


@admin.post("/sponsors")
async def create_sponsor(request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    fields = await form(request)
    try:
        sponsors.create(request.app.state.store, request.app.state.sponsorship,
                        name=fields.get("name", ""), url=fields.get("url", ""),
                        tier=fields.get("tier", ""), statement=fields.get("statement", ""),
                        priority=int(fields["priority"]) if fields.get("priority") else None)
    except (ValueError, TypeError) as error:
        return back(request, error=str(error))
    return back(request, notice="created")


@admin.post("/sponsors/{sponsor_id}")
async def update_sponsor(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    fields = await form(request)
    try:
        sponsors.update(request.app.state.store, request.app.state.sponsorship, sponsor_id,
                        name=fields.get("name"), url=fields.get("url"), tier=fields.get("tier") or None,
                        statement=fields.get("statement"),
                        priority=int(fields["priority"]) if fields.get("priority") else None)
    except (ValueError, TypeError) as error:
        return back(request, error=str(error))
    return back(request, notice="updated")


@admin.post("/sponsors/{sponsor_id}/logo")
async def upload_logo(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return Response('{"detail": "not authorized"}', status_code=403, media_type="application/json")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_LOGO_BODY:
            return Response('{"detail": "logo too large"}', status_code=413, media_type="application/json")
        data.extend(chunk)
    try:
        sponsors.update(request.app.state.store, request.app.state.sponsorship, sponsor_id, logo=bytes(data))
    except ValueError as error:
        return Response(json.dumps({"detail": str(error)}), status_code=422, media_type="application/json")
    return Response('{"state": "uploaded"}', media_type="application/json")


@admin.post("/sponsors/{sponsor_id}/logo/delete")
async def delete_logo(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    try:
        sponsors.update(request.app.state.store, request.app.state.sponsorship, sponsor_id, clear_logo=True)
    except ValueError as error:
        return back(request, error=str(error))
    return back(request, notice="logo_cleared")


@admin.post("/sponsors/{sponsor_id}/approve")
async def approve(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    fields = await form(request)
    try:
        starts, expires = [datetime.combine(date.fromisoformat(fields[key]), time(), UTC).timestamp()
                           if fields.get(key) else None for key in ("starts", "expires")]
        sponsors.approve(request.app.state.store, request.app.state.sponsorship, sponsor_id,
                         payment_id=fields.get("payment_id") or None, starts=starts, expires=expires)
    except (ValueError, TypeError) as error:
        return back(request, error=str(error))
    return back(request, notice="published")


@admin.post("/sponsors/{sponsor_id}/status")
async def change_status(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    fields = await form(request)
    try:
        sponsors.set_status(request.app.state.store, request.app.state.sponsorship, sponsor_id,
                            fields.get("status", ""))
    except ValueError as error:
        return back(request, error=str(error))
    return back(request, notice="status_changed")


@admin.post("/sponsors/{sponsor_id}/delete")
async def delete_sponsor(sponsor_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    try:
        sponsors.remove(request.app.state.store, request.app.state.sponsorship, sponsor_id)
    except ValueError as error:
        return back(request, error=str(error))
    return back(request, notice="deleted")


@admin.post("/payments/{payment_id}/verify")
async def verify_payment(payment_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    try:
        await run_in_threadpool(sponsors.verify, request.app.state.store, request.app.state.sponsorship, payment_id)
    except ValueError as error:
        return back(request, error=str(error))
    return back(request, notice="checked")


@admin.post("/payments/{payment_id}/reject")
async def reject_payment(payment_id: str, request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    try:
        sponsors.reject_payment(request.app.state.store, request.app.state.sponsorship, payment_id)
    except ValueError as error:
        return back(request, error=str(error))
    return back(request, notice="rejected")


@admin.post("/expire")
async def expire(request: Request):
    refusal = guard(request)
    if refusal:
        return refusal
    sponsors.expire(request.app.state.store, request.app.state.sponsorship)
    return back(request, notice="expired")
