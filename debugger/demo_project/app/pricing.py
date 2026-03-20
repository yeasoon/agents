def apply_discount(order: dict, pct: float = 0.10) -> dict:
    # Bug: mutates caller-owned state instead of returning a fresh discounted object.
    order["total"] = order["total"] * (1 - pct)
    return order
