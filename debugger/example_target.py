"""
example_target.py
-----------------
A deliberately buggy order-processing module.
Used to demonstrate the AutoScope agent.

Bug: applyDiscount() mutates the original order dict in place,
     causing processOrder() to return a lower total than expected.
"""


def fetch_order(order_id: str) -> dict:
    """Simulated DB fetch — returns a hardcoded order."""
    return {
        "id": order_id,
        "items": ["widget", "gadget"],
        "total": 120.00,
        "currency": "USD",
    }


def apply_discount(order: dict, pct: float = 0.10) -> dict:
    """
    BUG: mutates `order` in place instead of working on a copy.
    The caller's reference to `order` is modified unexpectedly.
    """
    order["total"] = order["total"] * (1 - pct)   # <-- bug here
    return order


def validate_order(order: dict) -> bool:
    """Checks the order has required fields."""
    required = {"id", "total", "currency"}
    return required.issubset(order.keys()) and order["total"] > 0


def process_order(order_id: str) -> dict:
    """
    Entry point.
    Expected: returns order with original total preserved, plus discounted_total field.
    Actual:   returns order with total already mutated (10 % too low).
    """
    order = fetch_order(order_id)
    discounted = apply_discount(order)       # BUG: this mutates `order`
    original_total = order["total"]          # BUG: already mutated to 108.00

    # Because apply_discount mutated order in place,
    # order["total"] is now 108.00, not 120.00
    if not validate_order(order):
        raise ValueError("Order validation failed after discount")

    return {
        "order_id": order_id,
        "original_total": original_total,    # will be wrong: 108.00 instead of 120.00
        "discounted_total": discounted["total"],
        "currency": order["currency"],
    }
