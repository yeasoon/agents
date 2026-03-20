import sys

from app.service import process_order


def main() -> int:
    order_id = sys.argv[1] if len(sys.argv) > 1 else "ORDER-42"
    result = process_order(order_id)
    print(result)
    # The failing command surfaces the business bug as a production-like runtime error.
    if result["original_total"] != 120.0:
        raise ValueError(
            f"original_total should be 120.0, got {result['original_total']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
