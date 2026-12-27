# Twiggy Genie · Python

Twiggy Genie is a simulated food-delivery service with a Python commerce API, a remote MCP server, and a streaming ordering chat. The provided seed contains 120 restaurants and 3,000 dishes in six Indian cities.

[Live Genie app](https://twiggy-genie-python-production.up.railway.app/) · [Health check](https://twiggy-genie-python-production.up.railway.app/health)

[Architecture diagrams](ARCHITECTURE.md) · [Requirement and file index](#where-each-requirement-lives) · [MCP test-token setup](#get-an-mcp-test-token) · [Evaluation results](#evaluation) · [CI results](https://github.com/Madhav-M01/twiggy-genie-python/actions/runs/52082012066)

## Where each requirement lives

| Brief | Implementation | How to see it |
| --- | --- | --- |
| M1 · Sign up, log in, profile, and user isolation | [Account routes](server.py#L260), [profiles and sessions](commerce.py#L83) | Sign up in the [live app](https://twiggy-genie-python-production.up.railway.app/) and open your city in the header to edit delivery preferences. |
| M2 · Catalogue, menus, cart, ETA, and order simulator | [Seed dataset](data/twiggy_genie_v1), [hours and ETA](catalog.py#L62), [cart rules](commerce.py#L310), [order state](commerce.py#L389) | [Order lifecycle diagram](ARCHITECTURE.md#order-lifecycle) and [MCP tool list](#get-an-mcp-test-token). |
| M3 · Bearer-authenticated MCP tools and confirmation | [HTTP transport](server.py#L143), [schemas and tool dispatcher](mcp.py), [Inspector check](verify_inspector.py) | [Live MCP endpoint](https://twiggy-genie-python-production.up.railway.app/mcp), [token setup](#get-an-mcp-test-token), and [passing Inspector run](https://github.com/Madhav-M01/twiggy-genie-python/actions/runs/52082012066). |
| M4 · Genie, clarification, cart edits, and explicit approval | [Genie dialogue](genie.py), [Web interface](public/index.html), [Browser chat and cart](public/app.js) | In the live chat, order a dish, say “make it two,” then review and approve the total. See the [checkout sequence](ARCHITECTURE.md#checkout-sequence). |
| M5 · Diet, allergens, budget, and prompt-injection guardrails | [Diet and allergen checks](commerce.py#L192), [transactional checkout](commerce.py#L349), [catalogue sanitization](catalog.py#L88), [second approval above ₹2,000](genie.py#L209) | [Guardrail regression tests](test_twiggy.py) exercise blocked items, invalid confirmations, prompt injection, and high-value orders. |
| M6 · At least 25 supplied end-to-end evaluations | [40 source intents](data/twiggy_genie_v1/intents.json), [evaluation runner](eval_twiggy.py) | [Measured results](#evaluation) and the local command under [Run locally](#run-locally). |
| Engineering · Deployment, documentation, and tests | [Dockerfile](Dockerfile), [volume startup](container_start.py), [architecture](ARCHITECTURE.md), [GitHub Actions workflow](.github/workflows/verification.yml) | [Live health endpoint](https://twiggy-genie-python-production.up.railway.app/health) and [13 passing regression tests](https://github.com/Madhav-M01/twiggy-genie-python/actions/runs/52082012066). |

### Good-to-have and bonus features

| Feature | Status | Where to find it |
| --- | --- | --- |
| G1 · Streaming replies and tool-call trace | Available | Open **Tool activity** below a Genie message. [Browser UI](public/app.js) · [Chat SSE](server.py#L162) |
| G2 · Preference memory | Last-order reorder | Try “my usual” after a previous order. [Genie dialogue](genie.py#L458) |
| G3 · Live order updates | Available | Watch the **Delivery** card and chat after checkout. [Order SSE](server.py#L245) |
| Voice input and output | Browser-dependent | Use the microphone in supported browsers. Enable **Read Genie replies aloud** in delivery preferences. [Browser UI](public/app.js) |
| Hinglish | Common ordering phrases | Try “veg kuch teekha under ₹300, bina moongfali”. [Intent parsing](genie.py#L40) |
| Group orders and weather or time-based suggestions | Future scope | — |

The hosted Genie uses the built-in intent parser. The [optional model setup](#model-and-hosting) covers an OpenAI-compatible endpoint for extra intent interpretation. The evaluator’s private test results are pending.

## Run locally

Use Python 3.11 or newer. No pip packages are needed. The standard library runs the API and SQLite database. Browser JavaScript handles the chat interface.

1. Run python server.py.
2. Open http://localhost:3001 and create an account.
3. Try “Order something spicy under ₹300, no peanuts, I’m vegetarian.”

For the regression suite, run python -m unittest -v. For the full sample evaluation, run python -X utf8 eval_twiggy.py. The health endpoint at /health reports the loaded catalogue counts.

## Get an MCP test token

Send this JSON profile to POST /api/eval/token. Each call returns a bearer token for a fresh account.

    curl -X POST http://localhost:3001/api/eval/token \
      -H "Content-Type: application/json" \
      -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

In MCP Inspector, use **Streamable HTTP** and send the bearer token in the Authorization header. Use http://localhost:3001/mcp for local testing or https://twiggy-genie-python-production.up.railway.app/mcp for the live app. The test token must come from the same origin as the MCP endpoint. The endpoint supports both the legacy initialize handshake and modern server/discover requests.

GitHub Actions runs verify_inspector.py with the official MCP Inspector CLI. The check obtains fresh tokens and verifies discovery, checkout, tracking, invalid confirmations, cross-account use, and replay rejection in both protocol eras.

| Tool | Purpose |
| --- | --- |
| search_restaurants | Find open restaurants and compatible dishes. |
| get_menu | Read a restaurant’s filtered menu. |
| add_to_cart | Add, set, remove, replace, or clear items. |
| view_cart | Read the current cart, total, ETA, and budget flags. |
| preview_order | Review the current cart and get a short-lived confirmation ID. |
| place_order | Submit the approved cart using that confirmation ID. |
| track_order | Read an order’s status and history. |
| cancel_order | Cancel before preparation begins. |

The client must display the preview and obtain the user’s approval before calling place_order. After an explicit additional approval above ₹2,000, set confirm_high_value to true. For an order above the default budget, disclose the total and set confirm_over_budget after the user approves it.

## Evaluation

| Metric | Local Python run |
| --- | ---: |
| Task success | 37 / 40 (92.5%) |
| Constraint violations | 0 |
| Mean tool calls | 2.08 |
| Mean latency | 50.44 ms |
| Model cost | $0.00 |

The runner uses a fresh database, creates a new profile per case, and drives the streaming chat over HTTP. It fixes the simulation clock at 19:30 IST so both catalogue opening windows are represented. Cases 5, 15, and 29 ask for biryani variants absent from the delivery city. They remain failed expectations, even though Genie safely declines to order. Case 6 refers to an absent restaurant, so its result covers safe refusal. The 13 regression tests cover unsafe ingredients, injected descriptions, cart edits, user isolation, spending approvals, and browser refresh or retry recovery.

## Model and hosting

Genie’s default intent parser handles English and common Hinglish ordering phrases. For additional interpretation, set GENIE_MODEL_BASE_URL, GENIE_MODEL_API_KEY, and GENIE_MODEL for an OpenAI-compatible endpoint. The model receives user messages and can suggest a dish or cuisine named by the user. It cannot authorize checkout.

The Dockerfile runs one Python service. Mount a persistent volume at /app/var for the default SQLite database. The container prepares the volume directory during startup and runs the server as the unprivileged Twiggy user. Set the health check to /health and ALLOWED_ORIGINS to the exact public HTTPS origin when routing through a hosted ingress. Leave ENABLE_EVAL enabled for judging builds so the evaluator can create accounts.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the checkout and simulator design.
