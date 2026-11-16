## TC-REQ-CART-02-01: Emptying the cart resets the counter
**Preconditions:** Signed in as the shopper; the cart holds a "Wireless Mouse".
**Steps:**
1. Empty the cart through the API (`DELETE /api/cart`).
2. Reload the page.
**Expected results:**
- The header counter shows "Cart (0)".
