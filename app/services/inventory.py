"""Stock ledger operations (tenant total + per-branch balance)."""
from sqlalchemy import select, update

from app.extensions import db
from app.models import InventoryBalance, Product, StockMovement
from app.services import tenancy
from app.services.errors import ConflictError, NotFoundError, StockConflictError, ValidationError
from app.services.money import MAX_STOCK


def _stock_of(product_id: int) -> int | None:
    return db.session.execute(
        select(Product.current_stock).where(
            Product.id == product_id, Product.tenant_id == tenancy.current_tenant_id()
        )
    ).scalar_one_or_none()


def _branch_balance(product_id: int, branch_id: int) -> InventoryBalance | None:
    return db.session.scalar(
        select(InventoryBalance).where(
            InventoryBalance.tenant_id == tenancy.current_tenant_id(),
            InventoryBalance.branch_id == branch_id,
            InventoryBalance.product_id == product_id,
        )
    )


def _move_branch_balance(product: Product, branch_id: int, delta: int) -> int:
    row = _branch_balance(product.id, branch_id)
    if row is None:
        # Legacy/directly-created product without a balance row: treat the
        # existing single-location stock as this branch's opening balance.
        before = max(0, int(product.current_stock) - delta) if delta > 0 else int(product.current_stock) - delta
        if before < 0:
            before = 0
        row = InventoryBalance(
            tenant_id=product.tenant_id, branch_id=branch_id,
            product_id=product.id, current_stock=before + delta,
        )
        if row.current_stock < 0:
            raise StockConflictError(f"Not enough stock at this branch for {product.name}.")
        db.session.add(row)
        db.session.flush()
        return row.current_stock
    result = db.session.execute(
        update(InventoryBalance)
        .where(
            InventoryBalance.id == row.id,
            InventoryBalance.current_stock + delta >= 0,
            InventoryBalance.current_stock + delta <= MAX_STOCK,
        )
        .values(current_stock=InventoryBalance.current_stock + delta)
    )
    if result.rowcount != 1:
        if row.current_stock + delta < 0:
            raise StockConflictError(
                f"Not enough stock for {product.name} at this branch. Available: {row.current_stock}."
            )
        raise StockConflictError(f"Branch stock for {product.name} cannot exceed {MAX_STOCK}.")
    db.session.expire(row, ["current_stock"])
    return row.current_stock


def change_stock(
    product: Product,
    delta: int,
    movement_type: str,
    *,
    reference_type: str | None = None,
    reference_id: int | None = None,
    reason: str | None = None,
    branch_id: int | None = None,
) -> int:
    """Apply a signed stock delta atomically and append a ledger row."""
    if type(delta) is not int or abs(delta) > MAX_STOCK:
        raise ValidationError("Stock changes must be bounded whole numbers.")
    tenant_id = tenancy.current_tenant_id()
    branch_id = int(branch_id or tenancy.current_branch_id())
    if product.tenant_id != tenant_id:
        raise NotFoundError("Product not found.")
    before_total = _stock_of(product.id)
    if before_total is None:
        raise NotFoundError("Product no longer exists.")
    conditions = [
        Product.id == product.id,
        Product.tenant_id == tenant_id,
        Product.current_stock + delta >= 0,
        Product.current_stock + delta <= MAX_STOCK,
    ]
    if movement_type in ("sale", "purchase", "adjustment"):
        conditions.append(Product.is_archived.is_(False))
    result = db.session.execute(
        update(Product).where(*conditions).values(current_stock=Product.current_stock + delta)
    )
    if result.rowcount != 1:
        available = _stock_of(product.id)
        if available is None:
            raise NotFoundError("Product no longer exists.")
        if available + delta < 0:
            raise StockConflictError(
                f"Not enough stock for {product.name}. "
                f"Available: {available} {product.unit}, requested: {-delta}."
            )
        if available + delta > MAX_STOCK:
            raise StockConflictError(f"Stock for {product.name} cannot exceed {MAX_STOCK}.")
        raise ConflictError("Archived products cannot receive new stock transactions.")

    _move_branch_balance(product, branch_id, delta)
    balance = _stock_of(product.id)
    if balance is None:
        raise NotFoundError("Product no longer exists.")

    db.session.add(StockMovement(
        tenant_id=tenant_id, branch_id=branch_id,
        product_id=product.id, quantity_change=delta,
        movement_type=movement_type, reference_type=reference_type,
        reference_id=reference_id, reason=(reason or None), balance_after=balance,
    ))
    db.session.expire(product, ["current_stock"])
    return balance


def set_absolute_stock(product: Product, new_stock: int, reason: str) -> int:
    """Explicit stock adjustment with optimistic concurrency on current stock."""
    if type(new_stock) is not int or not 0 <= new_stock <= MAX_STOCK:
        raise ValidationError(
            f"Stock must be a whole number between 0 and {MAX_STOCK}.",
            {"new_stock": f"Enter a whole number between 0 and {MAX_STOCK}."},
        )
    expected = product.current_stock
    delta = new_stock - expected
    if delta == 0:
        raise ValidationError(
            "The new quantity matches the current stock, so there is nothing to adjust.",
            {"new_stock": "Enter a different quantity."},
        )
    tenant_id = tenancy.current_tenant_id()
    branch_id = tenancy.current_branch_id()
    result = db.session.execute(
        update(Product)
        .where(
            Product.id == product.id, Product.tenant_id == tenant_id,
            Product.current_stock == expected, Product.is_archived.is_(False),
        )
        .values(current_stock=new_stock)
    )
    if result.rowcount != 1:
        raise StockConflictError(
            "Stock changed while you were adjusting it. Reload the product and try again."
        )
    _move_branch_balance(product, branch_id, delta)
    db.session.add(StockMovement(
        tenant_id=tenant_id, branch_id=branch_id,
        product_id=product.id, quantity_change=delta,
        movement_type="adjustment", reason=reason, balance_after=new_stock,
    ))
    db.session.expire(product, ["current_stock"])
    return new_stock


def opening_movement(product: Product, quantity: int, branch_id: int | None = None) -> None:
    tenant_id = product.tenant_id or tenancy.current_tenant_id()
    branch_id = int(branch_id or tenancy.current_branch_id())
    db.session.add(StockMovement(
        tenant_id=tenant_id, branch_id=branch_id,
        product_id=product.id, quantity_change=quantity,
        movement_type="opening", reason="Opening stock at product creation",
        balance_after=quantity,
    ))
    if quantity > 0:
        row = db.session.scalar(select(InventoryBalance).where(
            InventoryBalance.tenant_id == tenant_id,
            InventoryBalance.branch_id == branch_id,
            InventoryBalance.product_id == product.id,
        ))
        if row is None:
            db.session.add(InventoryBalance(
                tenant_id=tenant_id, branch_id=branch_id,
                product_id=product.id, current_stock=quantity,
            ))
        else:
            row.current_stock = quantity


def low_stock_query():
    return select(Product).where(
        Product.tenant_id == tenancy.current_tenant_id(),
        Product.is_archived.is_(False),
        Product.current_stock <= Product.low_stock_threshold,
    )
