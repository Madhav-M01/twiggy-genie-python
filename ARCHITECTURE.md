# Twiggy Genie architecture

[System overview](#system-overview) · [Checkout sequence](#checkout-sequence) · [Data model](#data-model) · [Order lifecycle](#order-lifecycle) · [Feature index](README.md#where-each-requirement-lives)

## System overview

```mermaid
flowchart TD
    Browser["Genie web app<br/>Streaming chat, live cart, order tracking"]
    Client["MCP client<br/>MCP Inspector or an assistant with bearer support"]
    subgraph Service["Twiggy Python service on Railway"]
        HTTP["HTTP routes and bearer authentication<br/>server.py"]
        Genie["Genie dialogue and confirmation<br/>genie.py"]
        Tools["Shared tool schemas and dispatcher<br/>mcp.py"]
        Commerce["Commerce rules and checkout<br/>commerce.py"]
        Catalogue["In-memory catalogue index<br/>catalog.py"]
        HTTP -->|"Chat requests"| Genie
        HTTP -->|"MCP and commerce routes"| Tools
        Genie -->|"Calls the same tools"| Tools
        Tools --> Commerce
        Commerce --> Catalogue
    end
    Seed["Seed JSON<br/>Restaurants and dishes"]
    Store[("SQLite on the Railway volume<br/>Users, sessions, carts, confirmations, orders, chats")]
    Browser -->|"HTTPS and SSE"| HTTP
    Client -->|"Streamable HTTP over HTTPS"| HTTP
    Seed -->|"Load at startup"| Catalogue
    Commerce --> Store
    HTTP -->|"Save and restore chat turns"| Store
```

Genie chat and MCP requests share one Python tool dispatcher. The dispatcher validates tool arguments and invokes the commerce service under the bearer token’s authenticated account. SQLite stores profiles, sessions, carts, confirmations, order snapshots, and chat state. The menu catalogue is read-only and indexed in memory at startup.

## Checkout sequence

```mermaid
sequenceDiagram
    actor User as Diner
    participant Web as Genie web app
    participant Genie as Genie dialogue
    participant Tools as MCP tool dispatcher
    participant Shop as Commerce and SQLite
    participant Tracking as Order events endpoint
    User->>Web: Request a meal
    Web->>Genie: Send message with account token
    Genie->>Tools: search_restaurants, add_to_cart
    Tools->>Shop: Apply diet, allergen, budget and ETA rules
    Genie->>Tools: preview_order
    Tools->>Shop: Record confirmation for user and cart revision
    Shop-->>Genie: Total, ETA and expiring confirmation ID
    Genie-->>Web: Show cart preview and total
    User->>Web: Approve the preview
    opt Total exceeds INR 2000
        Genie-->>Web: Ask again for approval of the total
        User->>Web: Give a second approval
    end
    Genie->>Tools: place_order with confirmation ID
    Tools->>Shop: Check confirmation and recompute cart eligibility
    alt Approval and cart remain valid
        Shop->>Shop: Consume confirmation, insert order and clear cart atomically
        Shop-->>Tools: Return the saved order
        Tools-->>Genie: Return the order result
        Genie-->>Web: Send the order event
        Web->>Tracking: Subscribe to delivery updates
        Tracking-->>Web: Stream order status changes
    else Approval or cart is invalid
        Shop-->>Genie: Return a checkout error
        Genie-->>Web: Explain the error and request a new review as needed
    end
```

Preview mints a short-lived random ID and stores its digest with the owner, cart revision, and expiry. A cart or profile edit increments the revision. Place order opens a SQLite write transaction, checks ownership, expiry, replay status, and revision, then recomputes price, ETA, diet, allergens, and restaurant opening status. It consumes the ID, inserts the order, and clears the cart in that same transaction.

Genie stores the active ID server-side and only places an order after an affirmative user turn. Above ₹2,000 it asks again and requires another affirmative turn. Third-party MCP clients must obtain and attest to consent through the documented tool arguments.

Cart and ETA questions preserve the active preview when its revision and expiry still match. The browser sends a turn ID with each message. A repeated completed turn replays that response instead of executing its tools again. Recent turns are stored under the authenticated user and restored after a refresh without exposing confirmation IDs.

## Data model

```mermaid
erDiagram
    USERS ||--o{ SESSIONS : has
    USERS ||--|| CARTS : owns
    USERS ||--o{ CONFIRMATIONS : receives
    USERS ||--o{ ORDERS : places
    USERS ||--o{ CHATS : starts
    RESTAURANTS ||--o{ DISHES : lists
    USERS {
        text id PK
        text email UK
        text profile
    }
    SESSIONS {
        text token PK
        text user_id FK
        real expires
    }
    CARTS {
        text user_id PK
        integer revision
        text lines
        text constraints
    }
    CONFIRMATIONS {
        text id PK
        text user_id FK
        integer revision
        real expires
        integer used
    }
    ORDERS {
        text id PK
        text user_id FK
        real placed
        real cancelled
        text snapshot
    }
    CHATS {
        text user_id PK
        text id PK
        text state
    }
```

SQLite stores accounts, sessions, carts, confirmations, orders, and chats. Restaurants and dishes come from the seed JSON. Cart lines reference dish IDs, and each order stores its own checkout snapshot.

## Search and conversation

Listings expose a fixed set of structured fields. The ingestion layer discards restaurant descriptions, which prevents instructions in those fields from reaching Genie or MCP clients. The profile’s diet and allergen rules apply both at discovery and when an item is added or submitted. With any declared allergen, dishes with missing allergen information are excluded. If the catalogue does not track the requested allergen, Genie declines to verify a dish.

Genie asks one question when the user gives no meaningful ordering constraint or an edit cannot be associated with one cart line. It retains an unresolved edit so a dish-name or quantity reply can finish it. A multi-dish request is added in one transaction using the money left after existing items. The parser keeps qualifiers such as “chicken” in “chicken biryani” and handles negative instructions without mutating the cart.

## Order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: 15 seconds after checkout
    ACCEPTED --> PREPARING: 30 seconds after checkout
    PREPARING --> OUT_FOR_DELIVERY: 45 seconds after checkout
    OUT_FOR_DELIVERY --> DELIVERED: 60 seconds after checkout
    PLACED --> CANCELLED: User cancels
    ACCEPTED --> CANCELLED: User cancels
    DELIVERED --> [*]
    CANCELLED --> [*]
```

ETA is preparation time plus a simulated travel time. Travel uses the profile coordinates when supplied, otherwise the city center. Straight-line distance is multiplied by 1.2, then converted to minutes at 20 km/h with a four-minute minimum. Order stage is derived from the stored placement timestamp and advances every 15 seconds. The order event stream reports stage changes. Cancellation is available during PLACED or ACCEPTED.
