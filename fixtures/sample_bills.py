"""Saved replay fixtures for the 60-second ImpulseLedger demo."""

from __future__ import annotations

from typing import Any

REPLAY_BILLS: dict[str, dict[str, Any]] = {
    "demo_bill_1": {
        "merchant": "Nawab Biryani House (Swiggy)",
        "bill_type": "food_delivery",
        "date": "2026-12-24",
        "time": "23:10",
        "items": [
            {
                "name": "Hyderabadi Chicken Biryani",
                "quantity": 1,
                "amount": 280.0,
                "box": {"x": 0.08, "y": 0.32, "w": 0.84, "h": 0.06},
                "confidence": 0.98,
            },
            {
                "name": "Belgian Chocolate Brownie",
                "quantity": 1,
                "amount": 149.0,
                "box": {"x": 0.08, "y": 0.40, "w": 0.84, "h": 0.06},
                "confidence": 0.96,
            },
            {
                "name": "Masala Cola 300ml",
                "quantity": 1,
                "amount": 60.0,
                "box": {"x": 0.08, "y": 0.48, "w": 0.84, "h": 0.06},
                "confidence": 0.94,
            },
        ],
        "fees": 39.0,
        "taxes": 43.0,
        "discount": 0.0,
        "printed_total": 571.0,
    },
    "demo_bill_2": {
        "merchant": "Bowl & Spice (Zomato)",
        "bill_type": "food_delivery",
        "date": "2026-12-25",
        "time": "23:25",
        "items": [
            {
                "name": "Paneer Tikka Rice Bowl",
                "quantity": 1,
                "amount": 320.0,
                "box": {"x": 0.08, "y": 0.34, "w": 0.84, "h": 0.06},
                "confidence": 0.97,
            },
            {
                "name": "Mint Chaas",
                "quantity": 1,
                "amount": 55.0,
                "box": {"x": 0.08, "y": 0.42, "w": 0.84, "h": 0.06},
                "confidence": 0.95,
            },
        ],
        "fees": 30.0,
        "taxes": 35.0,
        "discount": 0.0,
        "printed_total": 440.0,
    },
}
