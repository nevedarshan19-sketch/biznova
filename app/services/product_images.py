"""Secure product image upload, re-encoding, thumbnailing and storage."""
import hashlib
import io
import os
import secrets
from pathlib import Path

from flask import current_app
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select

from app.extensions import db
from app.models import Product, ProductImage
from app.services import audit, tenancy
from app.services.errors import ConflictError, NotFoundError, ValidationError

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_SIDE = 6000
MAX_IMAGES_PER_PRODUCT = 8
THUMB_SIZE = (480, 480)
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}

# Declared content types mapped from actually-detocted image format (never trust upload MIME).
FORMAT_CONTENT_TYPE = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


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


def _read_upload(file_storage) -> tuple[bytes, str | None, str | None]:
    """Validate extension, size and real image bytes. Returns (raw_bytes, format, original_name)."""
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
        raise ValidationError("Image is too large.", {"image": "Images must be 5 MB or smaller."})
    try:
        with Image.open(io.BytesIO(data)) as probe:
            detected = (probe.format or "").upper()
            width, height = probe.size
            probe.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError("That file is not a readable image.", {"image": "Upload a valid JPEG, PNG or WEBP image."})
    if detected not in ALLOWED_FORMATS:
        raise ValidationError("Unsupported image format.", {"image": "Only JPEG, PNG and WEBP images are accepted."})
    if width < 1 or height < 1 or width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise ValidationError("Image dimensions are too large.", {"image": "Images must be at most 6000px per side and 25 megapixels."})
    return data, detected, original


def _encode(data: bytes) -> tuple[bytes, bytes, int, int]:
    """Fully decode and re-encode to JPEG, stripping EXIF/metadata and any appended payload."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA", "P"):
                rgba = image.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                image = canvas
            else:
                image = image.convert("RGB")
            width, height = image.size
            original_out = io.BytesIO()
            image.save(original_out, format="JPEG", quality=88, optimize=True, progressive=True)
            thumb = image.copy()
            thumb.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
            thumb_out = io.BytesIO()
            thumb.save(thumb_out, format="JPEG", quality=82, optimize=True)
            return original_out.getvalue(), thumb_out.getvalue(), width, height
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError("That image could not be processed.", {"image": "Upload a different JPEG, PNG or WEBP image."})


def _store_files(tenant_id: int, original_bytes: bytes, thumb_bytes: bytes):
    """Write a unique original/thumbnail pair under the tenant upload folder."""
    token = secrets.token_hex(16)
    folder = _upload_root() / str(tenant_id)
    folder.mkdir(parents=True, exist_ok=True)
    original_key = f"{tenant_id}/{token}.jpg"
    thumb_key = f"{tenant_id}/{token}.thumb.jpg"
    original_path, thumb_path = _upload_root() / original_key, _upload_root() / thumb_key
    try:
        original_path.write_bytes(original_bytes)
        thumb_path.write_bytes(thumb_bytes)
    except Exception:
        _unlink_quietly(original_path, thumb_path)
        raise
    return original_key, thumb_key, original_path, thumb_path


def _unlink_quietly(*paths) -> None:
    for path in paths:
        if path is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _remove_keys(keys, keep=()) -> None:
    for key in keys:
        if key and key not in keep:
            try:
                resolve_key(key).unlink(missing_ok=True)
            except (OSError, NotFoundError):
                pass


def upload_image(product: Product, file_storage, user_id: int | None) -> ProductImage:
    tenant_id = tenancy.current_tenant_id()
    if product.tenant_id != tenant_id:
        raise NotFoundError("Product not found.")
    count = db.session.scalar(select(func.count(ProductImage.id)).where(
        ProductImage.tenant_id == tenant_id, ProductImage.product_id == product.id
    )) or 0
    if count >= MAX_IMAGES_PER_PRODUCT:
        raise ConflictError(f"A product can have at most {MAX_IMAGES_PER_PRODUCT} images. Remove one before uploading.")
    raw, _detected, original = _read_upload(file_storage)
    original_bytes, thumb_bytes, width, height = _encode(raw)
    sha256 = hashlib.sha256(original_bytes).hexdigest()
    original_key, thumb_key, original_path, thumb_path = _store_files(tenant_id, original_bytes, thumb_bytes)
    try:
        image = ProductImage(
            tenant_id=tenant_id, product_id=product.id, storage_key=original_key,
            thumbnail_key=thumb_key, original_name=original, content_type="image/jpeg",
            size_bytes=len(original_bytes), width=width, height=height, sha256=sha256,
            sort_order=count, is_primary=(count == 0), created_by=user_id,
        )
        db.session.add(image)
        db.session.flush()
        audit.log_event(
            "product.image_uploaded", "product", product.id,
            f"Uploaded image for {product.sku}", details={"image_id": image.id, "sha256": sha256},
            user_id=user_id,
        )
        db.session.commit()
        return image
    except Exception:
        db.session.rollback()
        _unlink_quietly(original_path, thumb_path)
        raise


def replace_image(image: ProductImage, file_storage, user_id: int | None) -> ProductImage:
    """Swap the stored file pair for an existing image, keeping its id, order and primary flag."""
    tenant_id = tenancy.current_tenant_id()
    if image.tenant_id != tenant_id:
        raise NotFoundError("Image not found.")
    raw, _detected, original = _read_upload(file_storage)
    original_bytes, thumb_bytes, width, height = _encode(raw)
    sha256 = hashlib.sha256(original_bytes).hexdigest()
    old_keys = [image.storage_key, image.thumbnail_key]
    previous_sha256 = image.sha256
    original_key, thumb_key, original_path, thumb_path = _store_files(tenant_id, original_bytes, thumb_bytes)
    try:
        image.storage_key = original_key
        image.thumbnail_key = thumb_key
        image.original_name = original
        image.content_type = "image/jpeg"
        image.size_bytes = len(original_bytes)
        image.width = width
        image.height = height
        image.sha256 = sha256
        audit.log_event(
            "product.image_replaced", "product", image.product_id,
            "Replaced product image",
            details={"image_id": image.id, "sha256": sha256, "previous_sha256": previous_sha256},
            user_id=user_id,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        _unlink_quietly(original_path, thumb_path)
        raise
    _remove_keys(old_keys, keep=(original_key, thumb_key))
    return image


def get_image_or_404(image_id: int) -> ProductImage:
    image = db.session.get(ProductImage, image_id)
    if image is None or image.tenant_id != tenancy.current_tenant_id():
        raise NotFoundError("Image not found.")
    return image


def delete_image(image: ProductImage, user_id: int | None) -> None:
    tenant_id = tenancy.current_tenant_id()
    if image.tenant_id != tenant_id:
        raise NotFoundError("Image not found.")
    product_id = image.product_id
    was_primary = image.is_primary
    keys = [image.storage_key, image.thumbnail_key]
    db.session.delete(image)
    db.session.flush()
    remaining = db.session.scalars(
        select(ProductImage).where(ProductImage.tenant_id == tenant_id, ProductImage.product_id == product_id)
        .order_by(ProductImage.sort_order, ProductImage.id)
    ).all()
    if was_primary and remaining:
        remaining[0].is_primary = True
    audit.log_event("product.image_deleted", "product", product_id, "Removed product image", user_id=user_id)
    db.session.commit()
    for key in keys:
        if key:
            try:
                resolve_key(key).unlink(missing_ok=True)
            except (OSError, NotFoundError):
                pass


def set_primary(image: ProductImage, user_id: int | None) -> ProductImage:
    tenant_id = tenancy.current_tenant_id()
    if image.tenant_id != tenant_id:
        raise NotFoundError("Image not found.")
    siblings = db.session.scalars(select(ProductImage).where(
        ProductImage.tenant_id == tenant_id, ProductImage.product_id == image.product_id
    )).all()
    for sibling in siblings:
        sibling.is_primary = sibling.id == image.id
    audit.log_event("product.image_primary", "product", image.product_id, "Set primary product image", user_id=user_id)
    db.session.commit()
    return image


def image_file(image: ProductImage, thumb: bool = False) -> Path:
    key = image.thumbnail_key if thumb and image.thumbnail_key else image.storage_key
    path = resolve_key(key)
    if not path.is_file():
        raise NotFoundError("Image file not found.")
    return path
