from app.orders import fetch_order
from app.pricing import apply_discount
from app.validation import validate_order


def process_order(order_id: str) -> dict:
    order = fetch_order(order_id)
    discounted = apply_discount(order)
    # This read is intentionally after discounting so the in-place mutation becomes observable.
    original_total = order["total"]

    if not validate_order(order):
        raise ValueError("Order validation failed after discount")

    return {
        "order_id": order_id,
        "original_total": original_total,
        "discounted_total": discounted["total"],
        "currency": order["currency"],
    }
