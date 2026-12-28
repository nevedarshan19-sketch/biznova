"""Multi-tenant shop media upload, cropping metadata, panoramic validation and profile helpers."""
import hashlib
import io
import json
import os
import secrets
from pathlib import Path

from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select

from app.extensions import db
from app.models import (
    BusinessSettings,
    DASHBOARD_LAYOUTS,
    SHOP_CATEGORIES,
    SHOP_MEDIA_KINDS,
    ShopMedia,
    utcnow,
)
from app.security import safe_next_url
from app.services import audit, tenancy
from app.services.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.services.money import MoneyError, parse_paise
from app.services.permissions import has_permission

MAX_IMAGE_BYTES = 7 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_IMAGE_SIDE = 8192
MAX_BY_KIND = {
    "logo": 1,
    "hero": 1,
    "interior": 8,
    "display": 8,
    "panorama": 4,
}
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MIN_PANORAMA_ASPECT = 1.8
MIN_PANORAMA_WIDTH = 1000
DEFAULT_HOTSPOTS_BY_KIND = {
    "hero": [
        {"x": 22, "y": 58, "label": "Record a sale", "link": "/sales/new"},
        {"x": 76, "y": 42, "label": "Products & stock", "link": "/products"},
    ],
    "interior": [
        {"x": 50, "y": 55, "label": "Inventory status", "link": "/products"},
    ],
    "display": [
        {"x": 45, "y": 50, "label": "Low-stock alerts", "link": "/products?stock=low"},
    ],
}


def _upload_root() -> Path:
    root = Path(current_app.config.get("UPLOAD_DIR") or (Path(current_app.instance_path) / "uploads"))
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_key(storage_key: str) -> Path:
    root = _upload_root().resolve()
    target = (root / storage_key).resolve()
    if root not in target.parents:
        raise NotFoundError("Image not found.")
    return target


def _clamp_int(raw, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(round(float(raw)))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _read_upload(file_storage) -> tuple[bytes, str, str, int, int]:
    if file_storage is None or not getattr(file_storage, "filename", ""):
        raise ValidationError("Choose an image file to upload.", {"image": "Choose a JPEG, PNG or WEBP image."})
    original = os.path.basename(str(file_storage.filename)).strip()[:160]
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in {"jpg", "jpeg", "png", "webp"}:
        raise ValidationError("Unsupported image type.", {"image": "Upload a .jpg, .png or .webp image."})
    data = file_storage.read(MAX_IMAGE_BYTES + 1)
    if not data:
        raise ValidationError("The uploaded image is empty.", {"image": "Choose a non-empty image file."})
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationError("Image is too large.", {"image": "Images must be 7 MB or smaller."})
    try:
        with Image.open(io.BytesIO(data)) as probe:
            detected = (probe.format or "").upper()
            width, height = probe.size
            probe.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError(
            "That file is not a readable image.",
            {"image": "Upload a valid JPEG, PNG or WEBP image."},
        )
    if detected not in ALLOWED_FORMATS:
        raise ValidationError(
            "Unsupported image format.",
            {"image": "Only JPEG, PNG and WEBP images are accepted."},
        )
    if width < 1 or height < 1 or width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise ValidationError(
            "Image dimensions are too large.",
            {"image": f"Images must be at most {MAX_IMAGE_SIDE}px per side and 40 megapixels."},
        )
    return data, detected, original, width, height


def is_genuine_panorama_dimensions(width: int, height: int) -> bool:
    if height <= 0:
        return False
    return width >= MIN_PANORAMA_WIDTH and (width / height) >= MIN_PANORAMA_ASPECT


def _encode_variant(image: Image.Image, max_width: int, max_height: int, fmt: str, quality: int = 84) -> bytes:
    copy = image.copy()
    copy.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    if fmt == "PNG":
        copy.save(buf, format="PNG", optimize=True)
    else:
        copy.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def _encode_shop_image(data: bytes, kind: str) -> tuple[bytes, bytes, bytes, str, str, int, int]:
    """Decode & re-encode image into full, medium, thumb (stripping EXIF and payloads)."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            image = ImageOps.exif_transpose(image)
            if kind == "logo":
                if image.mode not in ("RGBA", "RGB"):
                    image = image.convert("RGBA")
                elif image.mode == "P":
                    image = image.convert("RGBA")
                fmt, content_type, ext = "PNG", "image/png", "png"
                full_bytes = _encode_variant(image, 640, 640, fmt)
                medium_bytes = _encode_variant(image, 320, 320, fmt)
                thumb_bytes = _encode_variant(image, 160, 160, fmt)
            else:
                if image.mode in ("RGBA", "LA", "P"):
                    rgba = image.convert("RGBA")
                    canvas = Image.new("RGB", rgba.size, (15, 23, 21))
                    canvas.paste(rgba, mask=rgba.split()[-1])
                    image = canvas
                else:
                    image = image.convert("RGB")
                fmt, content_type, ext = "JPEG", "image/jpeg", "jpg"
                if kind == "panorama":
                    full_bytes = _encode_variant(image, 4096, 2048, fmt, quality=85)
                    medium_bytes = _encode_variant(image, 2048, 1024, fmt, quality=80)
                    thumb_bytes = _encode_variant(image, 720, 360, fmt, quality=76)
                else:
                    full_bytes = _encode_variant(image, 1920, 1280, fmt, quality=86)
                    medium_bytes = _encode_variant(image, 1280, 854, fmt, quality=82)
                    thumb_bytes = _encode_variant(image, 640, 426, fmt, quality=78)
            width, height = image.size
            return full_bytes, medium_bytes, thumb_bytes, content_type, ext, width, height
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError(
            "That image could not be processed.",
            {"image": "Upload a different JPEG, PNG or WEBP image."},
        )


def _delete_files(keys: list[str | None]) -> None:
    for key in keys:
        if key:
            try:
                resolve_key(key).unlink(missing_ok=True)
            except (OSError, NotFoundError):
                pass


def validate_hotspots(raw) -> list[dict]:
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            items = json.loads(raw)
        except (ValueError, TypeError):
            raise ValidationError("Invalid hotspot data.")
    else:
        items = raw
    if not isinstance(items, list):
        raise ValidationError("Hotspots must be a list.")
    cleaned = []
    for item in items[:8]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:40]
        if not label:
            continue
        link = safe_next_url(str(item.get("link") or "/products").strip(), "/products")
        x = _clamp_int(item.get("x"), 50, 4, 96)
        y = _clamp_int(item.get("y"), 50, 4, 96)
        cleaned.append({"x": x, "y": y, "label": label, "link": link})
    return cleaned


def upload_shop_media(file_storage, kind: str, actor, form=None) -> ShopMedia:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can manage shop images.")
    form = form or {}
    kind = (kind or "").strip().lower()
    if kind not in SHOP_MEDIA_KINDS:
        raise ValidationError("Choose a valid shop photo category.", {"kind": "Invalid category."})
    tenant_id = actor.tenant_id

    raw, _detected, original, raw_w, raw_h = _read_upload(file_storage)
    genuine_pano = False
    if kind == "panorama":
        if not is_genuine_panorama_dimensions(raw_w, raw_h):
            raise ValidationError(
                "This photograph is not a genuine panoramic image. Panoramic 360° uploads must be wide "
                f"equirectangular images (at least {MIN_PANORAMA_WIDTH}px wide and width:height ≥ {MIN_PANORAMA_ASPECT}:1). "
                "Upload ordinary photos under Main shop photo, Interior, or Product display instead.",
                {"image": "Use a 2:1 equirectangular panorama or upload under Interior / Product display."},
            )
        genuine_pano = True

    replace_single = kind in ("logo", "hero")
    if not replace_single:
        existing_count = db.session.scalar(
            select(func.count(ShopMedia.id)).where(
                ShopMedia.tenant_id == tenant_id, ShopMedia.kind == kind
            )
        ) or 0
        limit = MAX_BY_KIND[kind]
        if existing_count >= limit:
            raise ConflictError(
                f"You can upload up to {limit} {kind} image{'s' if limit != 1 else ''}. Remove one before adding another."
            )

    full_bytes, medium_bytes, thumb_bytes, content_type, ext, width, height = _encode_shop_image(raw, kind)
    sha256 = hashlib.sha256(full_bytes).hexdigest()
    token = secrets.token_hex(16)
    rel_dir = Path("shops") / str(tenant_id)
    folder = _upload_root() / rel_dir
    folder.mkdir(parents=True, exist_ok=True)
    full_key = f"{rel_dir}/{token}.{ext}"
    medium_key = f"{rel_dir}/{token}.med.{ext}"
    thumb_key = f"{rel_dir}/{token}.thumb.{ext}"
    full_path = _upload_root() / full_key
    medium_path = _upload_root() / medium_key
    thumb_path = _upload_root() / thumb_key
    full_path.write_bytes(full_bytes)
    medium_path.write_bytes(medium_bytes)
    thumb_path.write_bytes(thumb_bytes)

    old_keys: list[str | None] = []
    try:
        previous = []
        if replace_single:
            previous = db.session.scalars(
                select(ShopMedia).where(ShopMedia.tenant_id == tenant_id, ShopMedia.kind == kind)
            ).all()

        title = str(form.get("title") or "").strip()[:120] or None
        caption = str(form.get("caption") or "").strip()[:240] or None
        crop_x = _clamp_int(form.get("crop_x"), 50, 0, 100)
        crop_y = _clamp_int(form.get("crop_y"), 50, 0, 100)
        zoom_pct = _clamp_int(form.get("zoom_pct"), 100, 100, 200)
        sort_order = int(db.session.scalar(
            select(func.coalesce(func.max(ShopMedia.sort_order), -1)).where(
                ShopMedia.tenant_id == tenant_id, ShopMedia.kind == kind
            )
        ) or -1) + 1
        default_hotspots = DEFAULT_HOTSPOTS_BY_KIND.get(kind, [])
        row = ShopMedia(
            tenant_id=tenant_id,
            kind=kind,
            title=title,
            caption=caption,
            storage_key=full_key,
            medium_key=medium_key,
            thumbnail_key=thumb_key,
            original_name=original,
            content_type=content_type,
            size_bytes=len(full_bytes),
            width=width,
            height=height,
            sha256=sha256,
            crop_x=crop_x,
            crop_y=crop_y,
            zoom_pct=zoom_pct,
            is_primary=(kind == "hero"),
            sort_order=sort_order,
            hotspots_json=json.dumps(default_hotspots) if default_hotspots else None,
            is_genuine_panorama=genuine_pano,
            created_by=actor.id,
        )
        db.session.add(row)
        db.session.flush()
        for item in previous:
            old_keys.extend([item.storage_key, item.medium_key, item.thumbnail_key])
            db.session.delete(item)
        db.session.flush()
        audit.log_event(
            "shop.media_uploaded", "shop_media", row.id,
            f"Uploaded shop {kind} image",
            details={"kind": kind, "sha256": sha256, "is_genuine_panorama": genuine_pano},
            user_id=actor.id,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        _delete_files([full_key, medium_key, thumb_key])
        raise

    _delete_files(old_keys)
    return row


def get_shop_media_or_404(media_id: int, tenant_id: int | None = None) -> ShopMedia:
    tenant_id = tenant_id or tenancy.current_tenant_id()
    item = db.session.get(ShopMedia, media_id)
    if item is None or item.tenant_id != tenant_id:
        raise NotFoundError("Shop image not found.")
    return item


def update_shop_media(media_id: int, form, actor) -> ShopMedia:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can edit shop images.")
    item = get_shop_media_or_404(media_id, actor.tenant_id)
    if "title" in form:
        item.title = str(form.get("title") or "").strip()[:120] or None
    if "caption" in form:
        item.caption = str(form.get("caption") or "").strip()[:240] or None
    if "crop_x" in form:
        item.crop_x = _clamp_int(form.get("crop_x"), item.crop_x, 0, 100)
    if "crop_y" in form:
        item.crop_y = _clamp_int(form.get("crop_y"), item.crop_y, 0, 100)
    if "zoom_pct" in form:
        item.zoom_pct = _clamp_int(form.get("zoom_pct"), item.zoom_pct, 100, 200)
    if "hotspots_json" in form:
        raw_hotspots = form.get("hotspots_json", "")
        if raw_hotspots.strip():
            item.hotspots_json = json.dumps(validate_hotspots(raw_hotspots))
        else:
            item.hotspots_json = None
    audit.log_event(
        "shop.media_updated", "shop_media", item.id,
        f"Updated shop {item.kind} image framing/details",
        user_id=actor.id,
    )
    db.session.commit()
    return item


def delete_shop_media(media_id: int, actor) -> None:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can remove shop images.")
    item = get_shop_media_or_404(media_id, actor.tenant_id)
    keys = [item.storage_key, item.medium_key, item.thumbnail_key]
    kind = item.kind
    db.session.delete(item)
    audit.log_event(
        "shop.media_deleted", "shop_media", media_id,
        f"Removed shop {kind} image", user_id=actor.id,
    )
    db.session.commit()
    _delete_files(keys)


def shop_media_file(item: ShopMedia, size: str = "full") -> Path:
    if size == "thumb" and item.thumbnail_key:
        key = item.thumbnail_key
    elif size == "medium" and item.medium_key:
        key = item.medium_key
    else:
        key = item.storage_key
    path = resolve_key(key)
    if not path.is_file():
        raise NotFoundError("Shop image file not found.")
    return path


def _ensure_settings(tenant_id: int) -> BusinessSettings:
    settings = db.session.scalar(
        select(BusinessSettings).where(BusinessSettings.tenant_id == tenant_id)
    )
    if settings is None:
        settings = BusinessSettings(
            tenant_id=tenant_id,
            business_name="BizNova",
            currency="INR",
            timezone="Asia/Kolkata",
            theme="light",
            state_code="27",
            invoice_prefix="INV",
            dashboard_layout="showcase",
        )
        db.session.add(settings)
        db.session.flush()
    return settings


def _parse_optional_balance(raw, label: str) -> int | None:
    text = str(raw or "").strip().replace(",", "")
    if text == "":
        return None
    try:
        return parse_paise(text, label, required=False, allow_blank=True)
    except MoneyError as exc:
        raise ValidationError(str(exc), {label.lower().replace(" ", "_"): str(exc)}) from exc


def update_shop_profile(form, actor) -> BusinessSettings:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can update shop profile.")
    settings = _ensure_settings(actor.tenant_id)
    errors = {}
    name = str(form.get("business_name", settings.business_name) or "").strip()
    if not name or len(name) > 120:
        errors["business_name"] = "Enter a shop name between 1 and 120 characters."
    category = str(form.get("category", settings.category or "") or "").strip()[:60]
    if category and category not in SHOP_CATEGORIES:
        errors["category"] = "Choose a valid business category."
    layout = str(form.get("dashboard_layout", settings.dashboard_layout or "showcase") or "showcase").strip()
    if layout not in DASHBOARD_LAYOUTS:
        errors["dashboard_layout"] = "Choose showcase, balanced or compact."
    address = str(form.get("address", settings.address or "") or "").strip()[:300]
    phone = str(form.get("phone", settings.phone or "") or "").strip()[:30]
    currency = str(form.get("currency", settings.currency or "INR") or "INR").strip().upper()
    if currency not in {"INR", "USD", "EUR", "GBP"}:
        errors["currency"] = "Choose a supported currency."

    cash_balance = settings.cash_balance_paise
    if "cash_balance" in form:
        try:
            cash_balance = _parse_optional_balance(form.get("cash_balance"), "Cash balance")
        except ValidationError as exc:
            errors["cash_balance"] = exc.message
    bank_balance = settings.bank_balance_paise
    if "bank_balance" in form:
        try:
            bank_balance = _parse_optional_balance(form.get("bank_balance"), "Bank balance")
        except ValidationError as exc:
            errors["bank_balance"] = exc.message
    if errors:
        raise ValidationError("Please fix the highlighted shop details.", errors)

    settings.business_name = name
    settings.category = category or None
    settings.dashboard_layout = layout
    settings.address = address or None
    settings.phone = phone or None
    settings.currency = currency
    settings.cash_balance_paise = cash_balance
    settings.bank_balance_paise = bank_balance
    audit.log_event(
        "shop.profile_updated", "settings", settings.id,
        "Updated personalized shop profile",
        details={"category": settings.category, "layout": settings.dashboard_layout, "currency": settings.currency},
        user_id=actor.id,
    )
    db.session.commit()
    return settings


def set_dashboard_layout(layout: str, actor) -> BusinessSettings:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can change the dashboard layout.")
    if layout not in DASHBOARD_LAYOUTS:
        raise ValidationError("Choose a valid dashboard layout.")
    settings = _ensure_settings(actor.tenant_id)
    settings.dashboard_layout = layout
    db.session.commit()
    return settings


def mark_onboarding(actor, *, completed: bool) -> BusinessSettings:
    if not has_permission("settings.manage", actor):
        raise ForbiddenError("Only the workspace owner can complete onboarding.")
    settings = _ensure_settings(actor.tenant_id)
    now = utcnow()
    if completed:
        settings.onboarding_completed_at = now
        audit.log_event("shop.onboarding_completed", "settings", settings.id, "Completed shop onboarding", user_id=actor.id)
    else:
        settings.onboarding_skipped_at = now
        audit.log_event("shop.onboarding_skipped", "settings", settings.id, "Skipped shop onboarding", user_id=actor.id)
    db.session.commit()
    return settings


def shop_profile(tenant_id: int | None = None) -> dict:
    """Return personalized shop visual identity strictly scoped to one tenant."""
    tenant_id = tenant_id or tenancy.current_tenant_id()
    items = db.session.scalars(
        select(ShopMedia)
        .where(ShopMedia.tenant_id == tenant_id)
        .order_by(ShopMedia.sort_order.asc(), ShopMedia.id.asc())
    ).all()
    logo = next((m for m in items if m.kind == "logo"), None)
    hero = next((m for m in items if m.kind == "hero"), None)
    interior = [m for m in items if m.kind == "interior"]
    display = [m for m in items if m.kind == "display"]
    panoramas = [m for m in items if m.kind == "panorama" and m.is_genuine_panorama]
    gallery = []
    if hero is not None:
        gallery.append(hero)
    gallery.extend(interior)
    gallery.extend(display)

    settings = BusinessSettings.get(tenant_id)
    completed = settings.onboarding_completed_at is not None
    skipped = settings.onboarding_skipped_at is not None
    checklist = [
        bool(settings.business_name and settings.business_name != "BizNova"),
        bool(settings.category),
        bool(logo),
        bool(hero),
        bool(interior or display),
        bool(panoramas),
    ]
    progress = int(round((sum(checklist) / len(checklist)) * 100))
    return {
        "logo": logo,
        "hero": hero,
        "interior": interior,
        "display": display,
        "gallery": gallery,
        "panoramas": panoramas,
        "gallery_json": [m.as_dict() for m in gallery],
        "panoramas_json": [m.as_dict() for m in panoramas],
        "has_photos": bool(gallery or panoramas),
        "onboarding_completed": completed,
        "onboarding_skipped": skipped,
        "needs_onboarding_prompt": (not completed and not skipped and not gallery and not logo),
        "completion_pct": progress,
        "categories": SHOP_CATEGORIES,
        "layouts": DASHBOARD_LAYOUTS,
        "limits": MAX_BY_KIND,
    }
