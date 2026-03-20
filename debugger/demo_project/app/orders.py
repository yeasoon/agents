def fetch_order(order_id: str) -> dict:
    return {
        "id": order_id,
        "items": ["widget", "gadget"],
        "total": 120.0,
        "currency": "USD",
    }

