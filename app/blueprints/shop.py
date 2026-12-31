"""Personalized digital shop: onboarding wizard, Shop Studio, media uploads and layout controls."""
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file

from app.blueprints.common import attempt
from app.blueprints.guards import active_required, feature_required, module_required
from app.extensions import db
from app.models import DASHBOARD_LAYOUTS, SHOP_CATEGORIES, SHOP_MEDIA_KINDS
from app.security import login_required
from app.services import shop_media
from app.services.errors import ServiceError
from app.services.money import money_input
from app.services.permissions import has_permission, permission_required

bp = Blueprint("shop", __name__, url_prefix="/shop")


def _wants_json() -> bool:
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )


@bp.get("/onboarding")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
def onboarding():
    profile = shop_media.shop_profile()
    if profile["onboarding_completed"] and request.args.get("redo") != "1":
        return redirect("/shop/studio", code=303)
    return render_template(
        "shop/onboarding.html",
        profile=profile,
        categories=SHOP_CATEGORIES,
        layouts=DASHBOARD_LAYOUTS,
        cash_value=money_input(g.business.cash_balance_paise) if g.business.cash_balance_paise is not None else "",
        bank_value=money_input(g.business.bank_balance_paise) if g.business.bank_balance_paise is not None else "",
    )


@bp.post("/onboarding/profile")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def onboarding_profile():
    result, errors, status = attempt(lambda: shop_media.update_shop_profile(request.form, g.user))
    if _wants_json():
        if errors:
            return jsonify({"ok": False, "errors": errors, "message": errors.get("_form", "Invalid shop details.")}), status
        return jsonify({
            "ok": True,
            "business_name": result.business_name,
            "category": result.category or "",
            "dashboard_layout": result.dashboard_layout,
            "currency": result.currency,
        }), 200
    if errors:
        flash(errors.get("_form", "Could not save shop profile."), "error")
        return redirect(request.form.get("next") or "/shop/onboarding", code=303)
    flash("Shop profile saved.", "success")
    return redirect(request.form.get("next") or "/shop/studio", code=303)


@bp.post("/onboarding/complete")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def onboarding_complete():
    shop_media.mark_onboarding(g.user, completed=True)
    flash(f"Welcome to {g.business.business_name}! Your digital shop is ready.", "success")
    return redirect("/", code=303)


@bp.post("/onboarding/skip")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def onboarding_skip():
    shop_media.mark_onboarding(g.user, completed=False)
    flash("Onboarding skipped — customize your shop anytime from My Shop.", "info")
    return redirect("/", code=303)


@bp.get("/studio")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
def studio():
    profile = shop_media.shop_profile()
    return render_template(
        "shop/studio.html",
        profile=profile,
        categories=SHOP_CATEGORIES,
        layouts=DASHBOARD_LAYOUTS,
        cash_value=money_input(g.business.cash_balance_paise) if g.business.cash_balance_paise is not None else "",
        bank_value=money_input(g.business.bank_balance_paise) if g.business.bank_balance_paise is not None else "",
    )


@bp.post("/profile")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def update_profile():
    result, errors, status = attempt(lambda: shop_media.update_shop_profile(request.form, g.user))
    if _wants_json():
        if errors:
            return jsonify({"ok": False, "errors": errors, "message": errors.get("_form", "Invalid shop details.")}), status
        return jsonify({
            "ok": True,
            "business_name": result.business_name,
            "category": result.category or "",
            "dashboard_layout": result.dashboard_layout,
            "currency": result.currency,
            "cash_balance_paise": result.cash_balance_paise,
            "bank_balance_paise": result.bank_balance_paise,
        }), 200
    if errors:
        flash(errors.get("_form", "Could not save shop details."), "error")
    else:
        flash("Shop details updated.", "success")
    return redirect("/shop/studio", code=303)


@bp.post("/layout")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def update_layout():
    layout = (request.form.get("dashboard_layout") or (request.get_json(silent=True) or {}).get("dashboard_layout") or "").strip()
    try:
        settings = shop_media.set_dashboard_layout(layout, g.user)
    except ServiceError as exc:
        if _wants_json():
            return jsonify({"ok": False, "message": exc.message}), exc.status_code
        flash(exc.message, "error")
        return redirect("/", code=303)
    if _wants_json():
        return jsonify({"ok": True, "dashboard_layout": settings.dashboard_layout}), 200
    flash(f"Dashboard layout switched to {settings.dashboard_layout}.", "success")
    return redirect("/", code=303)


@bp.post("/media/upload")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def upload_media():
    kind = (request.form.get("kind") or "").strip().lower()
    if kind not in SHOP_MEDIA_KINDS:
        msg = "Choose a valid photo category."
        if _wants_json():
            return jsonify({"ok": False, "message": msg}), 422
        flash(msg, "error")
        return redirect(request.form.get("return_to") or "/shop/studio", code=303)
    file_storage = request.files.get("image")
    try:
        item = shop_media.upload_shop_media(file_storage, kind, g.user, request.form)
    except ServiceError as exc:
        db.session.rollback()
        if _wants_json():
            return jsonify({"ok": False, "message": exc.message, "errors": exc.field_errors}), exc.status_code
        flash(exc.message, "error")
        return redirect(request.form.get("return_to") or "/shop/studio", code=303)
    if _wants_json():
        return jsonify({"ok": True, "media": item.as_dict()}), 201
    flash("Shop photo uploaded.", "success")
    target = request.form.get("return_to") or "/shop/studio"
    if not target.startswith("/shop/"):
        target = "/shop/studio"
    return redirect(target, code=303)


@bp.post("/media/<int(min=1,max=2147483647):media_id>/update")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def update_media(media_id):
    form = request.form if request.form else (request.get_json(silent=True) or {})
    try:
        item = shop_media.update_shop_media(media_id, form, g.user)
    except ServiceError as exc:
        db.session.rollback()
        if _wants_json():
            return jsonify({"ok": False, "message": exc.message}), exc.status_code
        flash(exc.message, "error")
        return redirect("/shop/studio", code=303)
    if _wants_json():
        return jsonify({"ok": True, "media": item.as_dict()}), 200
    flash("Photo framing and details updated.", "success")
    return redirect("/shop/studio", code=303)


@bp.post("/media/<int(min=1,max=2147483647):media_id>/delete")
@permission_required("settings.manage")
@module_required("shop")
@feature_required("shop")
@active_required
def delete_media(media_id):
    try:
        shop_media.delete_shop_media(media_id, g.user)
    except ServiceError as exc:
        db.session.rollback()
        if _wants_json():
            return jsonify({"ok": False, "message": exc.message}), exc.status_code
        flash(exc.message, "error")
        return redirect("/shop/studio", code=303)
    if _wants_json():
        return jsonify({"ok": True, "deleted_id": media_id}), 200
    flash("Shop photo removed.", "success")
    target = request.form.get("return_to") or "/shop/studio"
    if not target.startswith("/shop/"):
        target = "/shop/studio"
    return redirect(target, code=303)


@bp.get("/media/<int(min=1,max=2147483647):media_id>/<size>")
@login_required
@module_required("shop")
@feature_required("shop", allow_expired=True)
def media_file(media_id, size):
    if size not in {"full", "medium", "thumb"}:
        abort(404)
    item = shop_media.get_shop_media_or_404(media_id)
    path = shop_media.shop_media_file(item, size=size)
    # Authenticated tenant media: ETag conditional revalidation; after_request
    # forces Cache-Control: no-store so shared proxies never leak tenant images.
    return send_file(path, mimetype=item.content_type or "image/jpeg", conditional=True, etag=True)


@bp.get("/media")
@login_required
@module_required("shop")
@feature_required("shop", allow_expired=True)
def media_list():
    profile = shop_media.shop_profile()
    return jsonify({
        "ok": True,
        "logo": profile["logo"].as_dict() if profile["logo"] else None,
        "gallery": profile["gallery_json"],
        "panoramas": profile["panoramas_json"],
        "can_manage": has_permission("settings.manage"),
    })
