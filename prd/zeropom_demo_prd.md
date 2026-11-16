# ZeroPOM Demo Shop — Product Requirements

## 1. Product overview

The ZeroPOM Demo Shop is a small single-page web application used by a store team to manage
customer accounts and by shoppers to fill a cart. One page holds everything: a login form, a
users table with search, a "Create user" form, a product list and a cart counter in the header.
A hover-only "Account" menu in the header offers Profile, Settings and Log out.

On the first visit every visitor sees a cookie notice that covers the page until it is accepted.
All data is held in memory and is restored to a fixed seed state when the service restarts.

Seed data: three users (Alice Cohen — admin, Bob Levi — editor, Dana Mizrahi — viewer) and four
products (Wireless Mouse $24.99, Mechanical Keyboard $89.00, USB-C Hub $39.50, Laptop Stand $45.00).
The only valid account is `admin` / `admin123`.

## 2. Users and personas

- **Store administrator (Alice)** signs in, looks up customers, creates and removes accounts.
- **Shopper (Noa)** browses the product list and adds items to the cart; the header counter
  always shows how many items are in the cart.
- **Visitor** has not signed in yet. They see the cookie notice and the login form.
- **Integration partner** creates and reads accounts through the JSON API, and expects the
  web page to show the same data.

## 3. Requirements

### REQ-AUTH-01: Sign in with valid credentials

A visitor can sign in with a valid username and password, even when the cookie notice is still
covering the page. After signing in, the login form is replaced by a greeting and the users table
is shown.

Acceptance criteria:
1. Given a visitor who has not accepted cookies, When they enter `admin` / `admin123` and press
   "Log in", Then the greeting "Welcome, admin" is shown and the cookie notice is gone.
2. Given a visitor who has just signed in, When the page finishes loading, Then the users table
   lists the existing users, for example "Alice Cohen".
3. Given a visitor who has just signed in, When the greeting is shown, Then the "Log in" button
   is no longer displayed.

### REQ-AUTH-02: Wrong credentials are rejected with a clear message

A visitor who types a wrong password or an unknown username is not signed in and is told why. The
message does not reveal which of the two fields was wrong.

Acceptance criteria:
1. Given a visitor on the login form, When they enter `admin` with the password `wrong-password`
   and press "Log in", Then the message "Invalid username or password" is shown.
2. Given the same attempt, When the message is shown, Then the greeting "Welcome, admin" is not
   displayed.
3. Given a visitor on the login form, When they enter the unknown username `nobody` with any
   password and press "Log in", Then the same message "Invalid username or password" is shown.

### REQ-USERS-01: Accounts created through the API appear in the users table

An account created by an integration partner through the API is visible to the administrator in
the users table after the page is opened, with the same data the API returned.

Acceptance criteria:
1. Given an administrator who is signed in, When an account is created through the API, Then its
   row appears in the users table after the page is opened.
2. Given a row for an API-created account, When the administrator reads the ID column, Then it
   equals the ID the API returned.
3. Given an account created through the API with the role "editor", When the administrator reads
   the Role column of its row, Then it shows "editor".

### REQ-USERS-02: Accounts created through the form are stored correctly

The administrator can create an account with the "Create user" form. The form submits only when
Name and Email are filled in, shows a confirmation, and the stored account has exactly the values
that were typed.

Acceptance criteria:
1. Given the "Create user" form with Name, Email and Role filled in, When the administrator
   presses "Create", Then the confirmation "User created" is shown and the new row appears in
   the users table.
2. Given a new account, When its ID is read from the table, Then it has the format `U-` followed
   by digits.
3. Given a new account, When it is read through the API by that ID, Then its name, email and
   role equal the values typed into the form (the role is stored in lowercase).

### REQ-USERS-03: Deleting an account removes it

The administrator can delete an account with the trash icon (accessible name "Delete") at the end
of its row. The row disappears and a confirmation is shown.

Acceptance criteria:
1. Given the users table, When the administrator deletes the account "Dana Mizrahi", Then the
   message "User deleted" is shown.
2. Given the same deletion, When the table reloads, Then no row for "Dana Mizrahi" is displayed.
3. Given the same deletion, When the table reloads, Then the other accounts, for example
   "Alice Cohen", are still displayed.

### REQ-USERS-04: Searching filters the users table

The administrator can type into the "Search users" field to narrow the table. The search matches
name, email or role, ignores upper/lower case, and updates as the administrator types.

Acceptance criteria:
1. Given the users table shows all accounts, When the administrator types "Alice" into "Search
   users", Then only the row for "Alice Cohen" remains and the rows for "Bob Levi" and
   "Dana Mizrahi" are hidden.
2. Given the users table shows all accounts, When the administrator types "bob@" (part of an
   email address), Then only the row for "Bob Levi" remains.
3. Given a search is active, When the administrator clears the field, Then all accounts are shown
   again.

### REQ-CART-01: The cart counts and totals what the shopper adds

Each "Add to cart" button on a product card adds one unit of that product. The header counter
shows the total number of units, and the cart total is the sum of price times quantity.

Acceptance criteria:
1. Given an empty cart, When the shopper adds the "Wireless Mouse" twice, Then the counter shows
   "Cart (2)" and the cart total is 49.98.
2. Given an empty cart, When the shopper adds the "Wireless Mouse" and the "USB-C Hub", Then the
   counter shows "Cart (2)" and the cart total is 64.49.

### REQ-CART-02: The shopper can empty the cart

When the cart is emptied, the counter returns to zero. The cart can be emptied through the API
(`DELETE /api/cart`); the page does not offer a button for it yet.

Acceptance criteria:
1. Given a cart holding the "Wireless Mouse", When the cart is emptied through the API and the
   page is reloaded, Then the counter shows "Cart (0)".
2. Given an emptied cart, When the cart is read through the API, Then it contains no items and
   its total is 0.

### REQ-NAV-01: The Account menu gives access to Profile, Settings and Log out

The "Account" button in the header opens a menu only while the pointer rests on it. The menu items
are not reachable until the menu is open.

Acceptance criteria:
1. Given a signed-in user, When the page loads, Then the menu items "Profile" and "Settings" are
   not visible.
2. Given a signed-in user, When they hover "Account" and choose "Profile", Then the address
   changes to `#profile`.
3. Given a signed-in user, When they hover "Account" and choose "Settings", Then the address
   changes to `#settings`.
4. Given a signed-in user, When they hover "Account" and choose "Log out", Then the greeting
   "Welcome, admin" disappears and the "Log in" form is shown again.

## 4. Out of scope

Editing users, password reset, checkout and payment, and any page other than the one described
above.
