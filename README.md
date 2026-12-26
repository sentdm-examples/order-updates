<p align="center">
  <img src="docs/banner.svg" alt="Order and delivery updates with channel fallback, built on the Sent API" width="100%">
</p>

# Order and Delivery Updates with Channel Fallback

This project is an order dashboard and a customer tracking page for shops that ship products, built on the [Sent](https://sent.dm) messaging API. Staff create an order and move it from confirmed to shipped, out for delivery and delivered. Each step sends the customer a text, and the app does not choose the channel. It leaves the channel out of the request, so Sent picks the best one for that phone and tries another route when the first one fails. The dashboard records every attempt, so you can see which channel finally delivered each update.

<p>
  <a href="https://github.com/sentdm-examples/order-updates/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/sentdm-examples/order-updates/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12 or later" src="https://img.shields.io/badge/python-%E2%89%A53.12-3776ab?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Sent SDK 0.57" src="https://img.shields.io/badge/sentdm-0.57-000000">
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-green.svg">
</p>

<p>
  <a href="https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2Fsentdm-examples%2Forder-updates&project-name=order-updates&repository-name=order-updates&env=SENT_DM_API_KEY,BUSINESS_NAME,ADMIN_PASSWORD,DATABASE_URL&envDescription=Your%20Sent%20API%20key%2C%20your%20business%20name%2C%20an%20admin%20password%20and%20a%20Postgres%20connection%20string&envLink=https%3A%2F%2Fgithub.com%2Fsentdm-examples%2Forder-updates%23deploying"><img alt="Deploy with Vercel" src="https://vercel.com/button"></a>
  <a href="https://render.com/deploy?repo=https://github.com/sentdm-examples/order-updates"><img alt="Deploy to Render" src="https://render.com/images/deploy-to-render-button.svg"></a>
</p>

Both buttons deploy the app with a Postgres database that you provide, because neither Vercel nor Render keeps files between restarts on a free plan. The steps are under [Deploying](#deploying).

**Key Sent integration files**

- [`order_updates/sentclient.py`](order_updates/sentclient.py) is the only code that calls the Sent SDK: sends, status reads, templates and channels.
- [`order_updates/webhooks.py`](order_updates/webhooks.py) checks the webhook signature and handles each event.
- [`order_updates/updates.py`](order_updates/updates.py) builds every send with its template, parameters and idempotency key.
- [`order_updates/templates/`](order_updates/templates) holds the five templates that add the tracking link.

## The problem

A customer who orders online wants to know where the package is. A shop that sends every update by SMS loses the customers who never see SMS, and a shop that sends everything by WhatsApp loses the customers who are not on it. Most examples also pick one channel in code, so a failed message stays failed, and nobody can tell afterwards why a customer never heard about a delivery.

## What this repo solves

| Problem | How this repo handles it |
| --- | --- |
| Choosing one channel for everyone | Each update is sent with the channel left out. Sent detects the best channel for the phone number. |
| A message that fails on its first route | Sent reroutes it, up to 3 routes, and the app records each attempt with its channel, status and time. |
| No idea which channel delivered | The route log under every update shows each attempt, the final channel and the text as that channel rendered it. |
| A customer who needs a specific channel | An order can be pinned to SMS, WhatsApp or RCS. A pinned channel never falls back, and the page says so. |
| Duplicate texts after a double click or a retry | Every update has an idempotency key built from the order and the status. A retry after a Sent-side failure gets its own suffix. |
| Customers asking where the package is | Each order has a tracking page at `/track/<token>` that needs no sign in. |
| Fake or replayed webhooks | Signatures are checked in constant time, requests older than five minutes are refused and each event is processed once. |
| Texting someone who opted out | The order still advances, the update is recorded as blocked and nothing is sent. The opt out belongs to the phone number, so later orders for that number are blocked too. |
| Waiting for template approval | Each status has its own template with the tracking link and, until it is approved, falls back to Sent's standard order template. |

**Contents:** [Demo](#demo) · [Why a text may not send](#why-a-text-may-not-send) · [How it works](#how-it-works) · [Stack](#stack) · [Quick start](#quick-start) · [Screenshots](#screenshots) · [Channel behaviour](#channel-behaviour) · [Order statuses](#order-statuses) · [Configuration](#configuration) · [API](#api) · [Project layout](#project-layout) · [Deploying](#deploying) · [FAQ](#faq)

## Demo

<p align="center">
  <img src="docs/demo.gif" alt="A scroll through the order dashboard with its readiness card and order list, an order whose WhatsApp route failed and was rerouted to SMS, an update that failed with a fix hint, the customer tracking page and the sign-in page" width="100%">
</p>

The recording scrolls through the dashboard and the customer tracking page. It was captured from the running app. The orders are sample data for a fictional shop, and the routing events were posted to the webhook endpoint in the same signed format that Sent uses, because the Sent account behind the live tests has no WhatsApp channel yet.

## Why a text may not send

An order always saves. An update only reaches a phone when your Sent account is allowed to send to that country, and automatic fallback needs more than one channel. The dashboard has a Readiness card that shows which of these apply to you.

| What you see | Why it happens | What to apply for |
| --- | --- | --- |
| Updates fail with `BUSINESS_035` | The Sent account is not onboarded yet. | Finish identity and business verification (KYC) in the Sent dashboard. |
| Updates to US phones fail with `DELIVERY_003` | US carriers only accept registered business senders. | Register for 10DLC, the US business texting registration. It takes 1 to 3 business days. |
| Every update goes out by SMS, and a failed one is not retried on another channel | Fallback needs a second channel. Only SMS is connected. | Connect WhatsApp or RCS under **Channels** in the Sent dashboard, next to SMS. |
| A pinned channel fails and nothing else is tried | A pinned channel never falls back. | Switch the order to Auto, or fix the pinned channel. |
| The update is blocked with `BUSINESS_004` | The customer opted out of messages. | Nothing. Do not text them until they opt in again. |
| The text has no buttons | Buttons are part of some templates and some channels only. | Nothing. The update still carries the order number and the date. |

The dashboard shows Sent's error code and a short fix under any update that failed. [docs/sending-to-real-phones.md](docs/sending-to-real-phones.md) is the full how-to, with the registration checklist and the error codes.

Real fallback from WhatsApp to SMS needs both channels connected on your account. The routing logic in this app is covered by tests that post signed webhook events for a reroute, and the updates sent live during development were delivered over SMS to a verified test number. A WhatsApp to SMS reroute against a live WhatsApp channel has not been run, because the test account has none.

## How it works

One FastAPI app serves the dashboard, the tracking page, the JSON API and the webhook endpoint. Orders are stored in a local SQLite file or in Postgres, and everything that reaches a phone goes through Sent.

```mermaid
flowchart TB
    staff([Staff]) -->|"creates orders,<br/>moves them forward"| app["This app<br/>dashboard, tracking page, webhook"]
    app <--> db[("SQLite or Postgres")]
    app -->|"one update, channel omitted"| sent["Sent API"]
    sent -->|"WhatsApp, RCS or SMS,<br/>rerouted on failure"| phone([Customer phone])
    sent -->|"signed webhooks,<br/>one per attempt"| app
    phone -->|"opens the tracking link"| app
```

| Part | What it does | Where |
| --- | --- | --- |
| Dashboard | Shows stats, readiness, the order list and a dialog with the route log for each order | `order_updates/static/` |
| Tracking page | Shows a customer the steps of their order, the carrier and the tracking number | `order_updates/static/track.html` |
| Order logic | Creates orders, applies status changes, sends and retries updates | `order_updates/updates.py`, `order_updates/kinds.py` |
| Messenger | Is the only code that calls the Sent SDK and maps its errors | `order_updates/sentclient.py`, `order_updates/errors.py` |
| API and webhook | Routes requests, verifies webhook signatures and records message events | `order_updates/api.py`, `order_updates/webhooks.py`, `order_updates/lifecycle.py` |
| Readiness | Works out which channels exist, whether fallback is possible and whether US sending is set up | `order_updates/readiness.py` |
| Sign-in | Keeps the dashboard private behind a password and a signed session cookie | `order_updates/auth.py` |
| Storage | Keeps orders, messages, attempts and the webhook events already processed | `order_updates/models.py`, `order_updates/db.py` |

<p align="center">
  <img src="docs/flow.svg" alt="Sequence of an update: staff mark an order shipped, the app saves the update and sends it to Sent without a channel, Sent tries WhatsApp, reroutes to SMS when it fails, and signed webhooks return so that the app records every attempt" width="100%">
</p>

1. Staff create an order with a customer name, a mobile number, a summary, a carrier and an optional tracking number. The app saves it and sends the confirmation straight away.
2. Staff press the button for the next status. The server checks that the move is allowed and that the status has not already been sent.
3. The app saves the update with the idempotency key `order-<id>-<status>`, then calls `messages.send` with the approved template for that status.
4. When the order is on Auto, the request has no `channel`. Sent detects the best channel for the phone number and may try up to 3 routes.
5. Sent posts a signed webhook for every step: `message.queued`, `message.routed`, `message.sent`, `message.delivered`, and `message.failed` for a route that did not work.
6. The app verifies the signature, stores each attempt and updates the update's status and final channel.
7. Every text carries the order's tracking link when the app knows its public address. The customer opens it and sees the order move through its steps.

## Stack

| | |
| --- | --- |
| Runtime | Python 3.12 or later |
| Framework | FastAPI with Uvicorn |
| Data | SQLAlchemy 2 with SQLite by default, or Postgres when `DATABASE_URL` is set |
| Messaging | [`sentdm`](https://pypi.org/project/sentdm/) 0.57, the official Python SDK |
| Frontend | Static HTML, plain JavaScript modules and CSS with the Inter variable font bundled. There is no build step. |
| Tooling | Ruff, mypy in strict mode, pip-audit, GitHub Actions, CodeQL, Dependabot and Docker |

## Prerequisites

- Python 3.12 or later.
- A [Sent](https://app.sent.dm) account with an API key.
- A webhook secret, to follow an update through its attempts.
- WhatsApp or RCS next to SMS for real fallback. See [Why a text may not send](#why-a-text-may-not-send).

## Quick start

```bash
git clone https://github.com/sentdm-examples/order-updates.git
cd order-updates
python3 -m venv .venv
source .venv/bin/activate
pip install .
cp .env.example .env
```

Open `.env` and set `SENT_DM_API_KEY`, `BUSINESS_NAME` and `ADMIN_PASSWORD`. It is a good idea to begin with `SENT_SANDBOX=true`. In sandbox mode Sent checks every request but sends nothing, so a mistake costs nothing. Sandbox messages cannot be read back, so the app does not poll and updates stay at queued until you switch it off.

```bash
python -m order_updates.cli templates
uvicorn order_updates.main:app --port 8000
```

The dashboard is at <http://localhost:8000> and asks you to sign in with `ADMIN_PASSWORD`. The `templates` command creates the five templates in `order_updates/templates` that put the tracking link in the text, then shows which template each status will use. Set `PUBLIC_BASE_URL` to the address customers can reach, so the link works. Render and Vercel provide it by themselves.

To follow delivery and reroutes through webhooks, expose the app and register the webhook:

```bash
ngrok http 8000
python -m order_updates.cli webhook https://YOUR-TUNNEL.ngrok-free.app
```

The `webhook` command registers `/webhooks/sent` for message events and writes the signing secret into `.env`. Restart the app afterwards so that it picks the secret up. Without a secret the app still works, and it asks Sent for each message's status instead.

### What you will see in the terminal

Starting the app with a key and no webhook secret yet:

```text
SENT_DM_WEBHOOK_SECRET is not set. Delivery updates are read by asking Sent for the status instead.
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

Creating the tracking-link templates and checking which one each status will use, with `PUBLIC_BASE_URL` set:

```text
$ python -m order_updates.cli templates
order_confirmed_tracking: created, status PENDING
order_delivered_tracking: created, status PENDING
order_out_for_delivery_tracking: created, status PENDING
order_ready_for_pickup_tracking: created, status PENDING
order_shipped_tracking: created, status PENDING
Order confirmed: sent_Order_Confirmed
  Using sent_Order_Confirmed until order_confirmed_tracking is approved. It is PENDING.
```

The command prints one such pair for each status. A status switches to its own template as soon as Sent approves it, and running the command again shows the current choice. Without `PUBLIC_BASE_URL` it adds the line "Tracking link is off", and the dashboard's readiness card says the same.

## Screenshots

The screenshots come from the running app with sample data for a fictional shop.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/dashboard.png" alt="Order dashboard with stats and a readiness card that says WhatsApp is not set up"></td>
    <td width="50%"><img src="docs/screenshots/orders.png" alt="Order list with a status, the channel of the latest update, the carrier and a button for the next status"></td>
  </tr>
  <tr>
    <td align="center">The Readiness card says which channels exist and what fallback needs.</td>
    <td align="center">Each order shows its status, the channel of its latest update and the next step.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/route-log.png" alt="Route log for an order with a WhatsApp route that failed and an SMS route that delivered"></td>
    <td width="50%"><img src="docs/screenshots/failed-update.png" alt="A failed update with Sent's error code DELIVERY_003, a fix and a Retry button"></td>
  </tr>
  <tr>
    <td align="center">The route log shows a WhatsApp attempt that failed and the SMS route that delivered.</td>
    <td align="center">A failed update shows Sent's error code, a fix and a Retry button.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/tracking-page.png" alt="Customer tracking page with four steps and the carrier"></td>
    <td width="50%"><img src="docs/screenshots/sign-in.png" alt="Admin sign-in page with a password field"></td>
  </tr>
  <tr>
    <td align="center">The customer sees where the order stands without signing in.</td>
    <td align="center">The dashboard sits behind a sign-in page.</td>
  </tr>
</table>

## Channel behaviour

| Channel mode | What the app sends to Sent | What happens when a route fails |
| --- | --- | --- |
| Auto | No `channel` field | Sent reroutes to another channel that can reach the phone, up to 3 routes. |
| SMS only | `channel: ["sms"]` | The update fails. Nothing else is tried. |
| WhatsApp only | `channel: ["whatsapp"]` | The update fails. Nothing else is tried. |
| RCS only | `channel: ["rcs"]` | The update fails. Nothing else is tried. |

Sent fires `message.queued` and `message.routed` again for every reroute, and each reroute is charged as one attempt. The channel on a terminal event is the channel that was attempted, and `payload.body` is the text as that channel rendered it. The route log shows both. A message that Meta's sending limit rejects on WhatsApp reroutes to SMS only when an SMS route exists.

Sandbox responses are sample data, so reading a sandbox message back returns 404. The app does not poll in sandbox mode and keeps the update queued.

## Order statuses

| From | Allowed next statuses |
| --- | --- |
| Confirmed | Shipped, out for delivery, delivered |
| Shipped | Out for delivery, ready for pickup, delivered |
| Out for delivery | Ready for pickup, delivered |
| Ready for pickup | Delivered |

Skipping a step is allowed and going backwards is not. Posting the status an order already has changes nothing and sends nothing. An order whose customer opted out still advances, and its update is recorded as blocked. The opt out is stored per phone number in the `opt_outs` table, so it also covers orders placed later for the same number and stays in place if the order it arrived on is deleted. Orders marked as opted out before this table existed are copied into it when the app starts.

| Status | Templates, first approved wins | Variables |
| --- | --- | --- |
| Confirmed | `order_confirmed_tracking`, then `sent_Order_Confirmed` | `customer_name`, `order_number`, `tracking_link` |
| Shipped | `order_shipped_tracking`, then `sent_Order_Shipped` | `customer_name`, `order_number`, `tracking_link` |
| Out for delivery | `order_out_for_delivery_tracking`, then `sent_Delivery_Update_3` and `sent_Delivery_Update_4` | `order_number`, `delivery_date`, `tracking_link` |
| Delivered | `order_delivered_tracking`, then `sent_Delivery_Confirmation_5` | `customer_name`, `order_number`, `tracking_link` |
| Ready for pickup | `order_ready_for_pickup_tracking`, then `sent_Order_Pick_Up_No_Cta_4` | `customer_name`, `order_number`, `pickup_location`, `tracking_link` |

The `sent_` templates exist on every account and have no link, so a status uses one only until its own template is approved or when no public address is set. Each setting can hold a comma-separated list.

## Key integration points

An update is one call. Leaving `channel` out is what turns on automatic detection and fallback ([`order_updates/sentclient.py`](order_updates/sentclient.py)):

```python
client.messages.send(
    to=[phone],
    template={"name": template, "parameters": parameters},
    idempotency_key=key,
    **({"channel": [mode]} if mode != "auto" else {}),
)
```

Webhooks are verified before anything else happens. The signature is an HMAC-SHA256 over `id.timestamp.body`, compared in constant time ([`order_updates/webhooks.py`](order_updates/webhooks.py)):

```python
key = base64.b64decode(secret.removeprefix("whsec_"))
signed = f"{webhook_id}.{timestamp}.{body}".encode()
expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
```

Each event is claimed by its id before it is applied, and the claim is released when applying fails, so Sent delivers the event again and a finished event is never applied twice.

## Failure behavior

| What goes wrong | What the app does |
| --- | --- |
| Sent is slow or down | The call times out after 15 seconds, the update is marked as an error and the operator can retry. |
| The same status is posted twice | Nothing changes and no second text is sent. |
| A retry after a failure at Sent | The retry uses the same key with a numbered suffix, so Sent treats it as a new request. |
| The customer opted out | The update is recorded as blocked with `BUSINESS_004` and nothing is sent. |
| A pinned channel is not available | The update fails with Sent's reason and a fix, and no other channel is tried. |
| A webhook arrives out of order | The newest event by timestamp wins, and a delivered update never moves back. |
| A webhook names a message that does not exist | The event is stored and ignored. |
| The webhook secret is missing | The webhook answers 503. Texts still go out, and the app polls the status. |
| The app stops after Sent accepts an update but before the result is saved | Every minute a background sweep finds updates left pending for five minutes. Within an hour of the first attempt it sends them again with the same key, so Sent returns the first message and the customer gets one text. After that, or if the second attempt is also lost, the update is marked as an error with `outcome_unknown` so staff can check Sent before they retry. |
| A webhook never arrives for an update | The sweep reads the status from Sent for updates with no change in ten minutes, also in webhook mode. Checks get further apart as the update gets older, up to one every six hours. |
| Sent never reports a final result | After three days with no change the app stops checking and flags the update with `no_receipt`. The status stays as it is, and a later webhook still updates it. |
| The signature is wrong or the timestamp is more than five minutes old | The request is refused. |
| Processing a webhook fails | The event is released and the app answers 500, so Sent delivers it again. |
| A template is not approved | The next template in the list is used, and the readiness card says so. |
| Someone keeps guessing the password | After five failures within five minutes, sign-in answers 429. |

## Security design

Webhook signatures are verified, the dashboard sits behind a password and the tracking page exposes only one order per random token. The details are in [docs/security.md](docs/security.md), and [SECURITY.md](SECURITY.md) explains how to report a vulnerability.

## Configuration

All settings are environment variables, usually kept in `.env`. [`.env.example`](.env.example) is a good starting point.

| Variable | Default | Description |
| --- | --- | --- |
| `SENT_DM_API_KEY` | empty | Sent API key. Without it orders are saved and no text is sent. |
| `SENT_DM_WEBHOOK_SECRET` | empty | Webhook signing secret. Without it the app polls for status. |
| `SENT_SANDBOX` | `false` | Validate requests and send nothing. |
| `BUSINESS_NAME` | `Maple Street Goods` | Name on the dashboard. Its initials prefix order numbers. |
| `BUSINESS_TIMEZONE` | `America/New_York` | IANA timezone for dates. |
| `DEFAULT_COUNTRY_CODE` | `+1` | Code preselected in the new order form. |
| `CARRIERS` | `UPS,FedEx,USPS` | Carriers staff can choose, comma-separated. |
| `PICKUP_LOCATION` | empty | Address in the ready for pickup text. |
| `TEMPLATE_CONFIRMED` | built in | Confirmation templates, comma-separated. |
| `TEMPLATE_SHIPPED` | built in | Shipped templates. |
| `TEMPLATE_OUT_FOR_DELIVERY` | built in | Out for delivery templates. |
| `TEMPLATE_DELIVERED` | built in | Delivered templates. |
| `TEMPLATE_READY_FOR_PICKUP` | built in | Ready for pickup templates. |
| `ADMIN_PASSWORD` | empty | Sign-in password, 10 characters or more. Empty leaves the dashboard open. |
| `TRUST_PROXY` | empty | Proxies in front of the app, for rate limits. |
| `ORDERS_PER_HOUR_PER_IP` | `30` | Orders one address may create per hour. |
| `DATABASE_URL` | empty | Postgres connection string. `POSTGRES_URL` also works. |
| `PUBLIC_BASE_URL` | empty | Public address, used for the tracking link in each text. Render and Vercel set it for you. |
| `PRIVACY_URL` | empty | Privacy policy link on the tracking page. |
| `TERMS_URL` | empty | Terms link on the tracking page. |
| `PORT` | `8000` | HTTP port of the Docker image. |

Each status uses its own `order_*_tracking` template first and Sent's `sent_` template as the fallback, as listed under [Order statuses](#order-statuses). Template lists use the first approved name. With no `DATABASE_URL` the app keeps orders in `./data/orders.db`.

## API

These endpoints are open:

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/config` | Business name, carriers, timezone, default country code and links. |
| `GET` | `/api/track/:token` | One order's steps, carrier, tracking number and delivery date. |
| `POST` | `/webhooks/sent` | Receives Sent webhooks. |
| `GET` | `/healthz` | Liveness check. |

These endpoints belong to the dashboard. Everything except the three sign-in endpoints needs a valid session when `ADMIN_PASSWORD` is set:

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/admin/login` | Signs in with `{ "password": "..." }` and sets the session cookie. |
| `POST` | `/api/admin/logout` | Clears the session cookie. |
| `GET` | `/api/admin/session` | Says whether sign-in is required and whether the caller is signed in. |
| `GET` | `/api/admin/readiness` | Channels found on the account, whether fallback is possible and whether US sending is ready. |
| `GET` | `/api/admin/orders` | All orders with their updates and attempts. |
| `POST` | `/api/admin/orders` | Creates an order and sends the confirmation. Takes an optional `Idempotency-Key` header, described below. |
| `GET` | `/api/admin/orders/:id` | One order with its route log. |
| `POST` | `/api/admin/orders/:id/status` | Moves an order to a later status and sends its update. |
| `POST` | `/api/admin/messages/:id/retry` | Retries an update that failed. |

`Idempotency-Key` on `POST /api/admin/orders` is a UUID that makes a repeated request safe. For 24 hours, the same key with the same order details returns the original order with a 201 and sends no second text. After that the key expires and can create a new order.

| Status | Code | Reason |
| --- | --- | --- |
| 422 | `invalid_idempotency_key` | The key is not a UUID. |
| 422 | `idempotency_mismatch` | The key was already used with different order details. |

A repeat returns the order as it is at that moment. If the first request is still sending, the confirmation shows `pending` and changes to `queued` once Sent accepts it. Compare the order `id` to match the two responses.

```bash
curl -c cookies.txt -X POST http://localhost:8000/api/admin/login \
  -H "Content-Type: application/json" -d '{"password":"YOUR_ADMIN_PASSWORD"}'

curl -b cookies.txt -X POST http://localhost:8000/api/admin/orders \
  -H "Content-Type: application/json" \
  -d '{"customerName":"Emily Carter","phone":"+14155550132","summary":"Cast iron skillet","carrier":"UPS","channelMode":"auto"}'
```

## Project layout

```text
order-updates/
├── docs/
│   ├── screenshots/               Images used in this README
│   ├── security.md                Security design
│   └── sending-to-real-phones.md  Why a text may not send, and the registrations that fix it
├── order_updates/
│   ├── static/
│   │   ├── css/                   Styles
│   │   ├── fonts/                 The Inter variable font and its licence
│   │   ├── js/                    Dashboard, new order form, order details and tracking page modules
│   │   ├── index.html             The dashboard
│   │   ├── login.html             The sign-in page
│   │   └── track.html             The customer tracking page
│   ├── templates/                 The five templates that add the tracking link, created by the templates command
│   ├── main.py                    App factory, error handlers and static pages
│   ├── api.py                     Public, session and admin routes
│   ├── updates.py                 Creating orders, sending updates and retries
│   ├── kinds.py                   The update for each status and its template
│   ├── lifecycle.py               Message events, attempts and status polling
│   ├── reconcile.py               The background sweep for updates that are stuck in flight
│   ├── webhooks.py                Signature check and event handling
│   ├── state.py                   Shared app state and database sessions
│   ├── sentclient.py              The only code that calls the Sent SDK
│   ├── readiness.py               Channel and template checks
│   ├── auth.py                    Sign-in and session cookies
│   ├── ratelimit.py               Order rate limit
│   ├── middleware.py              Security headers and request size limit
│   ├── validation.py              Names, phone numbers and other input checks
│   ├── schemas.py                 Request and response shapes
│   ├── errors.py                  Turns Sent API errors into readable messages
│   ├── config.py                  Settings read from the environment
│   ├── models.py                  Database tables
│   ├── db.py                      Database engine and sessions
│   └── cli.py                     The templates and webhook commands
├── scripts/
│   └── lint_prose.py              The prose check used by CI
├── app.py                         Entry point that Vercel runs
├── Dockerfile                     Image for Render or any container host
├── pyproject.toml                 Dependencies and tool settings
└── render.yaml                    Render blueprint
```

## Deploying

The app is a long-running server that keeps no state in memory that matters. Hosts that stop the process between requests, such as Vercel, need Postgres and a webhook secret.

### Vercel

1. Click **Deploy with Vercel** and sign in. Vercel clones the repository into your GitHub account and runs it as a FastAPI app from `app.py`.
2. Enter `SENT_DM_API_KEY`, `BUSINESS_NAME`, `ADMIN_PASSWORD` and a Postgres `DATABASE_URL` when Vercel asks. [Neon](https://neon.tech) has a free Postgres plan.
3. Open the project address, then register the webhook from your own machine with `python -m order_updates.cli webhook https://YOUR-PROJECT.vercel.app`.
4. Add the printed secret to the project as `SENT_DM_WEBHOOK_SECRET` and redeploy.

Set `DATABASE_URL` to `sqlite:////tmp/orders.db` to try the app without a database. Vercel keeps `/tmp` only for the life of one function instance, so orders disappear after a short while.

### Render

The Render button above uses `render.yaml`. Set `SENT_DM_API_KEY`, `BUSINESS_NAME`, `ADMIN_PASSWORD` and a Postgres `DATABASE_URL` when Render asks. After the first deploy, register the webhook with your service address:

```bash
python -m order_updates.cli webhook https://YOUR-SERVICE.onrender.com
```

Then add the printed secret to the service as `SENT_DM_WEBHOOK_SECRET` and redeploy.

### Any container host

Use the `Dockerfile`. The image listens on `PORT`, defaults to 8000 and keeps SQLite data in `/app/data`, so mount a volume there if you do not use Postgres.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for the checks to run before a pull request, and [SECURITY.md](SECURITY.md) for reporting a vulnerability. The project is under the [MIT License](LICENSE).

## FAQ

**Why does the app not choose the channel itself?**

Sent already knows which channels can reach a phone, and it reroutes a failed message without another request. Choosing in this app would repeat that work and would lose the reroute.

**Do I need WhatsApp to use this?**

No. With only SMS connected, every update goes out by SMS and the app works. A failed update is not retried on another channel, because there is no other channel. Connect WhatsApp or RCS to get fallback.

**Can I pin an order to one channel?**

Yes. Choose SMS only, WhatsApp only or RCS only in the new order form. The update fails when that channel fails, and the dashboard says why.

**Why do I see two texts for one update?**

You should not. Each update has one idempotency key, so a double click or a retry returns the first message. A reroute is one message that tried more than one route.

**Why is an update still queued in sandbox mode?**

Sandbox responses are sample data and cannot be read back. Turn `SENT_SANDBOX` off to see real statuses.

**Why did an update to a US phone fail?**

US carriers need a registered sender. Finish 10DLC registration in the Sent dashboard, then use Retry on the failed update.

**Can customers reply to these texts?**

The order templates are one way. Replies go to Sent, and handling them is outside what this repo does.

**Where is the data kept?**

In `./data/orders.db` by default, or in the Postgres database named by `DATABASE_URL`.
