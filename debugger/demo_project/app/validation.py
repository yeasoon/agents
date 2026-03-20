def validate_order(order: dict) -> bool:
    required = {"id", "total", "currency"}
    return required.issubset(order.keys()) and order["total"] > 0
