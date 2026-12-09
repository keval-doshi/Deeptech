# DeeptechIndia.org

A discovery platform for Indian deep-tech startups, with an investor workspace and a **private, paid ranking system** for featured placement.

**Stack:** HTML5 + CSS3 + vanilla JavaScript · Python Flask (Jinja2 + REST API) · SQLAlchemy + Flask-Migrate · PostgreSQL (SQLite for local development) · Razorpay (with a local sandbox simulator) · Gunicorn.

---

## 1. Quick start (local development)

```bash
cd deeptechindia
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt        # on Windows, gunicorn installs but only runs on Linux/macOS
cp .env.example .env                   # defaults work for local development

flask --app app db upgrade             # create the schema from migrations
flask --app app seed                   # load clearly-labelled SAMPLE data
flask --app app run --debug            # http://127.0.0.1:5000
```

Demo accounts created by `seed` (development only):

| Role | Email | Password |
|---|---|---|
| Admin | admin@deeptechindia.local | Admin@12345 |
| Startup owner (Akashdeep Aerospace) | founder@deeptechindia.local | Founder@12345 |
| Investor (Meru Ventures) | investor@deeptechindia.local | Investor@12345 |

`flask --app app seed --reset` wipes and reloads the sample data. Every company, person, investor and amount in the seed is **fictional**.

**Demo imagery.** Startup covers, product and gallery photos come from Wikimedia Commons (CC BY / BY-SA / CC0 / public domain, credited at `/credits` and in `static/images/photos/CREDITS.json`; re-fetch with `python tools/fetch_images.py`). Founder portraits are randomuser.me placeholders, and startup/investor logos are original demo marks from `tools/generate_logos.py`. Replace all of these with each company's own uploads before launch.

Without SMTP configured, verification and password-reset emails are written to the server log. In debug mode the link is also shown as a flash message.

### Try the bidding flow
1. Sign in as the founder and open **Manage Bids** (`/dashboard/bids`).
2. Click **Place Bid** on #1 or #2, accept the terms, then click **Pay**.
3. With `PAYMENT_PROVIDER=mock`, a sandbox checkout page opens. **Simulate successful payment** sends an HMAC-signed webhook through the same verification and processing code that production uses.
4. The result page polls until the webhook has been processed, and the board and public ranking update.
5. With `PAYMENT_PROVIDER=razorpay` and **test** keys, Razorpay's real checkout opens instead. Pay with *Netbanking → any bank → Success* (or *Failure*). No webhook can reach a laptop, so after 20 seconds the result page asks Razorpay directly and shows *Payment confirmed* or *Payment failed*.

### Tests
```bash
pytest -q
```
185 tests cover legal pages and SEO endpoints, production settings, team invites and roles, investor verification, data export and account deletion, end-to-end journeys (founder signup → listing with proof document → bid → pay, investor introductions and contact sharing, profile editing, admin controls), authentication (hashing, verification, single-use reset links, open-redirect, CSRF, rate limiting), access control and IDOR, public-API data exposure, bid rules and idempotency, cumulative bids (paying only the difference), the Startup Map, and payment handling (signature checks, duplicate and out-of-order webhooks, failed and retried payments, amount mismatches, simultaneous bids, late captures, checkout expiry, paid rankings that never lapse, and refund requests and payment problem reports).

---

## 2. Project structure

```text
deeptechindia/
├── app.py                 # application factory, error handlers, security headers
├── config.py              # Development / Testing / Production config (env-driven)
├── extensions.py          # db, migrate, login_manager, csrf, limiter
├── commands.py            # flask seed | create-admin | bids maintain | payments reconcile
├── seed.py                # SAMPLE data
├── wsgi.py, gunicorn.conf.py, Dockerfile, docker-compose.yml
├── models/                # user, startup, founder, product, funding, investor, bid, payment, notification
├── routes/                # auth, startups, categories, funding, investors, startup_map, dashboard, bidding, payments, admin
├── services/              # ranking_service, bidding_service, payment_service, notification_service, audit_service, geo
├── utils/                 # security (RBAC, headers), uploads, validation, formatting
├── templates/             # one Jinja template per page + base/dashboard layouts
├── static/css/            # style.css (public), components.css (shared), dashboard.css (private app)
├── static/js/             # main, search, startup, bidding, investors, dashboard, auth, startup-map (ES module)
├── static/vendor/         # three.js subset for the Startup Map (built by tools/map_vendor_entry.js)
├── static/data/, data/    # Startup Map shapes and city list (see data/README.md)
├── static/images/         # hero image, icon sprite, generated category covers
├── migrations/            # Alembic migrations
├── tools/generate_art.py  # regenerates the category cover illustrations
├── tools/build_map_data.py# regenerates the Startup Map data from DataMeet and GeoNames
└── tests/
```

### Pages
`/` home · `/startups` directory · `/startups/<slug>` profile · `/categories`, `/categories/<slug>` · `/funding` · `/investors` (directory, or the workspace for investors) · `/map` (Startup Map) · `/startup/new` · `/dashboard`, `/dashboard/profile` (tab `#funding` = fundraising), `/dashboard/saved`, `/dashboard/team`, `/dashboard/payments`, `/dashboard/settings` · `/dashboard/bids`, `/dashboard/bids/review`, `/dashboard/bids/result/<id>`, `/dashboard/bids/history` · `/login`, `/register`, `/forgot-password`, `/reset-password/<token>` · `/admin`

### REST API (JSON)
| Method | Endpoint | Access |
|---|---|---|
| GET | `/api/startups`, `/api/startups/<slug>`, `/api/categories`, `/api/funding`, `/api/investors`, `/api/stats`, `/api/map` | public |
| POST | `/api/startups` | startup owner |
| PUT | `/api/startups/<id>`, `/api/startups/<id>/funding` | that startup's members |
| POST/DELETE | `/api/startups/<id>/founders`, `/products`, `/gallery`, `/updates` | that startup's members |
| POST | `/api/startups/<id>/save` | signed in |
| GET | `/api/dashboard/bids`, `/api/bids/history`, `/api/bids/<id>` | owner (own startup only) |
| POST | `/api/bids`, `/api/bids/<id>/cancel`, `/api/payments/checkout` | owner (own startup only) |
| POST | `/api/payments/webhook` | payment provider (signature-verified) |
| GET/PUT | `/api/investors/me` | investor |
| POST | `/api/introduction-requests` | verified investor |
| PUT | `/api/introduction-requests/<id>` | the startup's members |
| GET/POST | `/api/notifications`, `/api/notifications/read` | signed in |

Public responses never include bid amounts, qualifying bids or bid history. `tests/test_access.py` checks this.

### Startup Map (`/map`)
A tilted 3D India (three.js, drawn in the browser) with one pin per city; taller pins mean more startups. Startups are placed by the **City** and **State** on their profile, never the street address: `services/geo.py` matches the city against ~3,800 Indian places (old names such as Bangalore and Gurgaon, and startup neighbourhoods such as Koramangala or Hinjewadi, are understood). A startup whose city isn't recognised is shown at its state's centre; with neither, it is counted as "couldn't be placed". The City field on the listing and profile forms suggests known city names. Where WebGL is missing, the page still lists every startup by city. Data sources, licences and how to rebuild the files: `data/README.md`.

---

## 3. Teams, investor verification and personal data

- **Team members** (`/dashboard/team`): owners invite people by email. Invitations are single-use links valid for 7 days, and only a hash of the token is stored. Roles: **owner** (everything, including bids, payments and the team) and **editor** (company profile and introductions). A startup always keeps at least one owner. Accepting requires an account with the invited email address.
- **Founder shortcuts.** The dashboard's *Fundraising* card (and *I'm looking for funds* on the Looking for Funds and Investors pages) opens the Funding tab; ticking *We are currently looking for funds* lists the startup on `/funding`, where investors request introductions that the founder accepts or declines on the dashboard. *Saved Startups* lists what the founder saved or followed. Owners get a **Boost** button in the header and on their own profile that opens Manage Bids.
- **Introductions keep the contact on the platform.** A startup's contact email is not shown on its public profile or in the API. It is shared only when the founder accepts an investor's introduction request. The site then emails both sides each other's details with a reference ("Introduction #id, made through DeeptechIndia.org on <date> IST"). The investor then sees *Email the team* on the profile. Every request, acceptance and sent email is recorded in the audit log and listed under **Admin → Introductions** (`/admin#intros`).
- **Refunds, with a person in the loop** (`/admin#refunds`). If a payment succeeds but doesn't get the startup the position it paid for (other bids were confirmed first), the owner can keep it in their total or request a refund within 7 days from the payment's result page. Requesting takes the money off the ranking at once and can't be undone. If Razorpay marks a payment failed but the bank took money, the owner can report it with the Razorpay payment ID (`pay_…`) and an optional screenshot. Amount mismatches are queued automatically. Admins are emailed and see each case in **Admin → Refunds**: *Check with Razorpay* applies a payment Razorpay did capture, *Mark refunded* records the `rfnd_…` ID after refunding from the Razorpay dashboard, and *Close* explains to the founder why nothing is refunded. Founders are emailed at every step; the promise is a review within 2 working days.
- **Investor verification** (`/admin#investors`): admins verify investor profiles. Founders see a "Verified investor" or "Unverified" badge on every introduction request.
- **Data rights (DPDP Act 2023)** (`/dashboard/settings`): *Download my data* exports everything held about the user as JSON. *Delete my account* (password plus typing DELETE) erases personal data and disables sign-in. A sole founder's startup is deleted, or unlisted if it has payment records, which are retained for tax law. Startups with teammates pass to them, with the earliest member promoted to owner if needed. The last administrator can't delete their account.

- **Proof of company** (`/startup/new`): founders must upload one document showing the company is registered (incorporation certificate, DPIIT recognition, GST certificate…), as PDF, PNG, JPG or WebP up to 5 MB. Listings go live immediately with no approval step, and startups carry no "Verified" badge: investors check companies themselves. Documents are stored privately in `instance/proofs/` (never under `/static`) and can only be downloaded at `/startups/<id>/proof-document` by the startup's team and admins (*Admin → Startups*). Admins can still unpublish a listing.

## 4. Private bidding system

**Model.** Bids are **cumulative**: a startup's bid is the total it has paid, and raising it costs only the difference. If A has paid ₹500 and B holds #1 with ₹600, #1 needs ₹700 in total, so A pays ₹200. Each startup holds at most one *active* (confirmed) bid, whose `amount_paise` is that running total; each bid's `charge_paise` is what it cost (the top-up). A paid position **never expires**: it is held until another startup outbids it. The public ranking is computed only from active bids: highest total first, and the startup that reached the total first wins a tie. The result is materialised in `ranking_positions`, which stores position and startup and **no amounts**.

**Rules (admin-configurable in `/admin#rules`):** opening bid ₹100 · increment ₹100 · every payment a multiple of ₹100 · 10 paid positions · held until outbid (no expiry) · 20-minute checkout window · ₹10,00,000 cap on a single payment · global on/off switch.

**Flow and safeguards**
1. **Board.** The server computes each position's qualifying bid, its *minimum next bid* (qualifying bid + increment, the total needed) and the *minimum payment* (that total minus what the owner's startup has already paid), excluding the owner's own bid. The owner enters what to pay now. Owners can only bid for positions above their current one. Competitor identities are never returned.
2. **`POST /api/bids`.** The server re-validates against live data while holding a row lock on `bidding_rules` (`SELECT … FOR UPDATE` on PostgreSQL), which serialises every ranking-changing operation. A client-generated idempotency key (unique per startup) turns double-submits into replays. A partial unique index allows only one pending checkout per startup.
3. **`POST /api/payments/checkout`.** The bid is validated again, then a provider order is created. The DB lock is released before the network call.
4. **Confirmation.** Only a webhook whose HMAC signature verifies, or a direct server-to-server status query to the provider (`reconcile`), can mark a payment paid. Browser callbacks only redirect to a status page.
   - Webhook events are de-duplicated by provider event id, and a paid payment is never processed twice (`order.paid` after `payment.captured` is a no-op).
   - The amount and currency must match the order, otherwise the payment is flagged for review and nothing is ranked.
   - A failed attempt followed by a successful retry on the same order is handled correctly.
   - The confirmed payment is added to the startup's total at that moment, so a capture that arrives after the owner cancelled, the checkout expired or a newer bid was paid still counts in full and never lowers the startup's bid.
   - Rankings are rebuilt in the same transaction; displaced startups get "outbid" notifications.
5. **Maintenance.** `flask --app app bids maintain` expires abandoned checkouts and rebuilds the ranking; run it from cron every 5 minutes.

Every bid, checkout, confirmation, failure, mismatch and admin rule change is written to `audit_logs` and `ranking_events`.

---

## 5. Payments (Razorpay)

Development uses `PAYMENT_PROVIDER=mock`, which production config refuses to start with. To switch to Razorpay **test mode**:

1. Create a Razorpay account and generate **test** API keys (`rzp_test_…`).
2. Create a webhook pointing to `https://<your-domain>/api/payments/webhook` with events `payment.captured`, `payment.failed` and `order.paid`, and set a webhook secret.
3. Set `PAYMENT_PROVIDER=razorpay`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET`.
4. For local webhook testing, expose your dev server with a tunnel (e.g. ngrok) and use that URL in step 2. Without one, test payments still complete: the result page queries Razorpay after 20 seconds and records the capture or the failure exactly as the webhook would.
5. Schedule `flask --app app payments reconcile` every 10 minutes to catch any webhooks that never arrived.

Checkout is Razorpay's hosted modal (`checkout.js`). No card or bank data ever reaches this server; only order and payment IDs and statuses are stored.

---

## 6. Security summary
- Werkzeug **scrypt** password hashing; single-use, time-limited, signed tokens for email verification (72 h) and password reset (1 h); equalised login timing; no account enumeration.
- Flask-Login sessions with HttpOnly, SameSite=Lax cookies (Secure in production) and role-based access control (`startup_owner`, `investor`, `admin`). Admin role cannot be self-assigned.
- CSRF protection on every form and on JSON requests (`X-CSRFToken` header). Only the signature-verified webhook is exempt.
- Rate limits on login, registration, password reset, bids, checkout, uploads and introduction requests (use Redis storage in production).
- ORM-only queries, LIKE-wildcard escaping, Jinja auto-escaping, DOM output escaped in JS, and a strict Content-Security-Policy plus security headers.
- IDOR protection: every private resource is scoped to the signed-in user's startup, and a 404 (not a 403) hides private IDs.
- Uploads are checked by extension, size and decoded content, re-encoded with Pillow (strips EXIF and polyglots), saved under random names, with an 8 MB request cap and 5 MB per image.
- Secrets come only from environment variables; `ProductionConfig.validate()` refuses to boot with unsafe settings.
- Audit log for financial and administrative actions.

---

## 7. Production deployment

### With Docker (recommended)
`docker compose up -d --build` runs everything: Caddy (automatic HTTPS), Gunicorn, PostgreSQL, Redis, the scheduled jobs and nightly backups.

1. Point your domain's DNS at the server and open ports 80 and 443.
2. `cp .env.example .env`, then fill it in. Set `DOMAIN`, `SITE_URL=https://<domain>`, `POSTGRES_PASSWORD` (letters and numbers only, because it goes inside a URL), `SECRET_KEY`, Razorpay keys, SMTP, `SENTRY_DSN` and the business details (`LEGAL_*`, `GRIEVANCE_OFFICER_*`). The app refuses to start while anything required is missing and lists what to fix.
3. `docker compose up -d --build`. Migrations and base data (`flask setup`: categories and bidding rules) run automatically.
4. `docker compose exec web flask --app wsgi create-admin`
   On a site that already has uploads, also run `docker compose exec web flask --app wsgi images small` once: it makes the small copies that cards and thumbnails use for images uploaded before they existed. New uploads get them automatically.
5. Set up an uptime monitor on `https://<domain>/health`, and submit `https://<domain>/sitemap.xml` in Google Search Console.
6. Set `LEGAL_REVIEWED=true` once a lawyer has approved the pages in `templates/legal/`. Until then they show a "draft" notice. Change `LEGAL_VERSION` in `config.py` whenever the text changes.

**Backups** are written nightly to `./backups` and kept for 30 days. Copy that folder to another server or cloud storage, because a backup on the same disk won't survive losing the server. To restore:

```bash
docker compose stop web scheduler
docker compose exec -T db dropdb -U deeptech deeptechindia
docker compose exec -T db createdb -U deeptech deeptechindia
docker compose exec -T db pg_restore -U deeptech -d deeptechindia --no-owner < backups/db-<date>.dump
docker compose run --rm --entrypoint sh -v "$PWD/backups:/backups" web -c "tar -xzf /backups/uploads-<date>.tar.gz -C static/uploads"
docker compose start web scheduler
```

### Without Docker
1. Provision PostgreSQL and Redis. Set `APP_ENV=production` and everything listed in `.env.example`.
2. `pip install -r requirements.txt && flask --app wsgi db upgrade && flask --app wsgi setup`
3. `flask --app wsgi create-admin` to create the first administrator. On a site that already has uploads, run `flask --app wsgi images small` once (see the Docker steps).
4. Serve with **Gunicorn** (`gunicorn -c gunicorn.conf.py wsgi:app`) behind nginx or Caddy terminating **HTTPS**. Never use `flask run` in production. Serve `/static/` directly from nginx, and set `client_max_body_size 8m`.
5. Cron: `bids maintain` every 5 minutes, `payments reconcile` every 10 minutes.
6. Backups: nightly `pg_dump -Fc` to off-site storage with 30-day retention, plus a copy of `static/uploads/` and the private `instance/proofs/` folder (or move uploads to S3-compatible object storage). Test restores regularly.
7. Monitoring: Sentry (`SENTRY_DSN`), Gunicorn access/error logs to your log platform, uptime checks on `/` and alerts on webhook `error` rows.

Automated checks run on GitHub for each push (`.github/workflows/ci.yml`): lint, the tests on SQLite and PostgreSQL, and migrations on PostgreSQL. To run the tests on PostgreSQL locally, set `TEST_DATABASE_URL` to an empty test database. Its tables are dropped after each test. For example:

```bash
TEST_DATABASE_URL="postgresql://user:password@127.0.0.1:5432/deeptech_test" pytest -q
```

Both `DATABASE_URL` and `TEST_DATABASE_URL` accept `postgresql://` or `postgres://`; the app switches them to the installed psycopg2 driver (SQLAlchemy 2.1 would otherwise look for psycopg 3, which isn't installed). A password containing `@`, `:` or `/` must be URL-encoded: `@` becomes `%40`.

---

## 8. Decisions and credentials still needed

These are implemented with sensible defaults but need a business or legal owner before launch:

| Item | Current default | Decision needed |
|---|---|---|
| Payment provider and account | Razorpay integration; mock sandbox locally | KYC'd merchant account, live keys, webhook secret, GST invoicing |
| Bid pricing | Cumulative: earlier payments count, so raising a bid costs only the difference. Bids confirmed before this rule keep their amount (they are not re-added) | — (decided) |
| Refunds | Confirmed bids are non-refundable; displaced startups are not refunded | Refund policy for outbid or unplaced paid bids (admins are alerted to unplaced paid bids) |
| Simultaneous payments | Accepted; the amount decides the position and the earlier confirmation wins ties | Alternatively hold a position during checkout, or auto-refund |
| Positions, increments | 10 positions held until outbid, ₹100 opening and increment | Commercial pricing |
| Disclosure | "Promoted #n" badge plus footer note | Legal review of paid-placement disclosure (ASCI guidelines) |
| Listing approval | No approval: listings go live immediately; a proof-of-company document (PDF/image) is required at registration and admins can unpublish | Which documents count as proof |
| Email | SMTP via env vars | Transactional email provider and sender domain (SPF/DKIM) |
| Legal pages | Drafts in `templates/legal/`, shown with a "draft" notice | Lawyer review of the Terms of Use, Privacy Policy (DPDP Act 2023), Refund Policy and promoted-listing terms, then set `LEGAL_REVIEWED=true` |
