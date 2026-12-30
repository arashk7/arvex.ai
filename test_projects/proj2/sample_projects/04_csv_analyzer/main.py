"""A small, runnable CSV analyzer using deterministic embedded data."""

from __future__ import annotations

import csv
import io
from collections import defaultdict


CSV_DATA = """date,product,category,quantity,unit_price
2024-01-03,Notebook,Stationery,3,4.50
2024-01-08,Coffee Mug,Kitchen,2,12.00
2024-01-15,Pen Set,Stationery,5,3.20
2024-02-02,Desk Lamp,Office,1,29.99
2024-02-11,Tea Towels,Kitchen,4,6.50
2024-02-20,Planner,Stationery,2,11.75
"""


def load_rows() -> list[dict[str, str]]:
    """Parse the embedded CSV and return its rows as dictionaries."""
    return list(csv.DictReader(io.StringIO(CSV_DATA)))


def analyze(rows: list[dict[str, str]]) -> None:
    """Print overall and per-category sales summaries."""
    category_totals: defaultdict[str, float] = defaultdict(float)
    total_revenue = 0.0
    total_units = 0

    for row in rows:
        quantity = int(row["quantity"])
        revenue = quantity * float(row["unit_price"])
        total_units += quantity
        total_revenue += revenue
        category_totals[row["category"]] += revenue

    print(f"Rows analyzed: {len(rows)}")
    print(f"Units sold: {total_units}")
    print(f"Total revenue: ${total_revenue:,.2f}")
    print("Revenue by category:")
    for category in sorted(category_totals):
        print(f"  {category}: ${category_totals[category]:,.2f}")


if __name__ == "__main__":
    analyze(load_rows())
