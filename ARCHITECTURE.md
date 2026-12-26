# Architecture

Genie chat and MCP requests share one Python tool dispatcher. The dispatcher validates tool arguments and invokes the commerce service under the bearer token’s authenticated account. SQLite stores profiles, sessions, carts, confirmations, order snapshots, and chat state. The menu catalogue is read-only and indexed in memory at startup.

## Confirmation

Preview mints a short-lived random ID and stores its digest with the owner, cart revision, and expiry. A cart or profile edit increments the revision. Place order opens a SQLite write transaction, checks ownership, expiry, replay status, and revision, then recomputes price, ETA, diet, allergens, and restaurant opening status. It consumes the ID, inserts the order, and clears the cart in that same transaction.

Genie stores the active ID server-side and only places an order after an affirmative user turn. Above ₹2,000 it asks again and requires another affirmative turn. Third-party MCP clients must obtain and attest to consent through the documented tool arguments.

Cart and ETA questions preserve the active preview when its revision and expiry still match. The browser sends a turn ID with each message. A repeated completed turn replays that response instead of executing its tools again. Recent turns are stored under the authenticated user and restored after a refresh without exposing confirmation IDs.

## Search and conversation

Listings expose a fixed set of structured fields. The ingestion layer discards restaurant descriptions, which prevents instructions in those fields from reaching Genie or MCP clients. The profile’s diet and allergen rules apply both at discovery and when an item is added or submitted. With any declared allergen, dishes with missing allergen information are excluded. If the catalogue does not track the requested allergen, Genie declines to verify a dish.

Genie asks one question when the user gives no meaningful ordering constraint or an edit cannot be associated with one cart line. It retains an unresolved edit so a dish-name or quantity reply can finish it. A multi-dish request is added in one transaction using the money left after existing items. The parser keeps qualifiers such as “chicken” in “chicken biryani” and handles negative instructions without mutating the cart.

## Delivery

ETA is preparation time plus a simulated travel time. Travel uses the profile coordinates when supplied, otherwise the city center. Straight-line distance is multiplied by 1.2, then converted to minutes at 20 km/h with a four-minute minimum. Order stage is derived from the stored placement timestamp and advances every 15 seconds. The order event stream reports stage changes. Cancellation is available during PLACED or ACCEPTED.
