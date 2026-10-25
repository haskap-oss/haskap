# T-CART: a percentage discount drops the cents.

<!-- haskap-ticket v2 -->

## Problem

Customers report that a 10% discount on a 19.99 cart gives 18.99 at checkout; it should be 17.99. Discounts on round amounts look right.

## Expected files

- cart.py

## Definition of done

1. A percentage discount keeps the cents: 10% off 19.99 totals 17.99.
2. Totals that were right stay right.

## Acceptance criteria

- AC1: A percentage discount keeps the cents: total([{"price": 19.99, "qty": 1}], percent_off=10) is 17.99.

## Notes

(none)
