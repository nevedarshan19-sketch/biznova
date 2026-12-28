"""Per-tenant personalized shop media: logo, storefront, gallery and genuine 360° panoramas."""
import json

from sqlalchemy import CheckConstraint, Index

from app.extensions import db
from app.models.base import TimestampMixin

SHOP_MEDIA_KINDS = ("logo", "hero", "interior", "display", "panorama")


class ShopMedia(db.Model, TimestampMixin):
    __tablename__ = "shop_media"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(
        db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    kind = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(120), nullable=True)
    caption = db.Column(db.String(240), nullable=True)
    storage_key = db.Column(db.String(255), nullable=False)
    medium_key = db.Column(db.String(255), nullable=True)
    thumbnail_key = db.Column(db.String(255), nullable=True)
    original_name = db.Column(db.String(160), nullable=True)
    content_type = db.Column(db.String(40), nullable=False, default="image/jpeg")
    size_bytes = db.Column(db.Integer, nullable=False)
    width = db.Column(db.Integer, nullable=False)
    height = db.Column(db.Integer, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    crop_x = db.Column(db.Integer, nullable=False, default=50, server_default="50")
    crop_y = db.Column(db.Integer, nullable=False, default=50, server_default="50")
    zoom_pct = db.Column(db.Integer, nullable=False, default=100, server_default="100")
    is_primary = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    sort_order = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    hotspots_json = db.Column(db.Text, nullable=True)
    is_genuine_panorama = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('logo', 'hero', 'interior', 'display', 'panorama')",
            name="ck_shop_media_kind",
        ),
        CheckConstraint("size_bytes > 0", name="ck_shop_media_size"),
        CheckConstraint("crop_x >= 0 AND crop_x <= 100", name="ck_shop_media_crop_x"),
        CheckConstraint("crop_y >= 0 AND crop_y <= 100", name="ck_shop_media_crop_y"),
        CheckConstraint("zoom_pct >= 100 AND zoom_pct <= 200", name="ck_shop_media_zoom"),
        Index("ix_shop_media_tenant_kind_sort", "tenant_id", "kind", "sort_order", "id"),
    )

    @property
    def hotspots(self) -> list[dict]:
        if not self.hotspots_json:
            return []
        try:
            items = json.loads(self.hotspots_json)
            return items if isinstance(items, list) else []
        except (ValueError, TypeError):
            return []

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title or "",
            "caption": self.caption or "",
            "width": self.width,
            "height": self.height,
            "crop_x": self.crop_x,
            "crop_y": self.crop_y,
            "zoom_pct": self.zoom_pct,
            "is_primary": bool(self.is_primary),
            "is_genuine_panorama": bool(self.is_genuine_panorama),
            "hotspots": self.hotspots,
            "urls": {
                "full": f"/shop/media/{self.id}/full",
                "medium": f"/shop/media/{self.id}/medium",
                "thumb": f"/shop/media/{self.id}/thumb",
            },
        }
