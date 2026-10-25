# cart-discount (synthetic loop fixture: Diagnose and repair)

`repo/` is a tiny shopping cart with a seeded defect: `total()` floor-divides
the percentage discount (`//`), so a discount with cents loses them (10% off
19.99 totals 18.99, not 17.99). Its own tests (`tests/test_cart.py`,
`tests/test_lines.py`, four tests) pass on it: discounts on round amounts are
right. `ticket.md` reports the symptom (AC1).

`builder/` holds what a stand-in builder commits:

* `test_discount_repro.py`: the reproduction; it fails on the original version.
* `test_discount_passes.py`: a "reproduction" that passes on the original
  version (not the symptom): the not-reproduced case, and a regression check
  that does not check the defect.
* `cart-fixed.py`: the repair (true division); with `test_discount_regression.py`
  (25% off 2 x 9.99 is 14.98), which fails on the original and passes on it.
* `cart-breaks-lines.py`: a "repair" that fixes the discount and breaks
  `line_total` (a previously passing test fails).
* `test_cart-weakened.py`: `tests/test_cart.py` with one test deleted and one
  assertion loosened: a repair that weakens existing tests.

Standard library and pytest only; every run takes well under a second.
