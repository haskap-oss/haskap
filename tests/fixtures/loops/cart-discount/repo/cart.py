"""A tiny shopping cart (synthetic fixture for Diagnose and repair)."""


def line_total(item):
    """One line's amount: its price times its quantity."""
    return item["price"] * item["qty"]


def total(items, percent_off=0):
    """The cart's total after a percentage discount, rounded to cents."""
    subtotal = sum(line_total(i) for i in items)
    discount = subtotal * percent_off // 100
    return round(subtotal - discount, 2)
