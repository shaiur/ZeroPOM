## TC-REQ-CART-01-01: Two different products are counted and totalled
**Preconditions:** Signed in as the shopper; the cart is empty.
**Steps:**
1. Press "Add to cart" on the "Wireless Mouse" card ($24.99).
2. Press "Add to cart" on the "USB-C Hub" card ($39.50).
**Expected results:**
- The header counter shows "Cart (2)".
- The cart total, read through the API, equals the sum of both prices.
