# Twiggy Genie · Python

Twiggy Genie is a simulated food-delivery service with a Python commerce API, a remote MCP server, and a streaming ordering chat. The provided seed contains 120 restaurants and 3,000 dishes in six Indian cities.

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

In an MCP client such as MCP Inspector, use **Streamable HTTP**, set the endpoint to http://localhost:3001/mcp, and supply Authorization: Bearer <token>. On deployment, use the service’s HTTPS origin instead. The endpoint handles legacy initialize and modern server/discover requests. The modern MCP client supplies the protocol and method headers.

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

The Dockerfile runs one Python service. Mount a persistent volume and set TWIGGY_DB to a path inside the writable mount. Enable HTTPS at the hosting ingress, point its health check at /health, and set TRUST_PROXY=true when the hosting ingress supplies and controls the forwarding headers. Leave ENABLE_EVAL enabled for judging builds so the evaluator can create accounts. It can be set to false for an instance that does not need the endpoint.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the checkout and simulator design.
