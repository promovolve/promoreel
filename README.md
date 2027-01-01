# Promoreel

English | [日本語](README.ja.md)

Sell ad space on your own screens and web pages. Promoreel is a self-hosted marketplace for
interactive video ads: owners of screens set hours and prices, advertisers book them online, and the
ads play in a browser on each screen.

![An advertiser's booking page: each screen's hours, how often an ad plays, and a price per month](docs/images/book.png)

- **Owners** divide a screen's week into kinds of hours with their own prices, accept or decline each
  order, and play their own videos, notices, news and weather in the time nobody bought.
- **Advertisers** design video ads with text, QR codes and questions in the built-in
  [Cuelay](https://github.com/promovolve/cuelay) editor, book by the month, week or day, and see
  plays, scans, answers and coupon use.
- **The operator** (you) approves organisations and slots, sets the fee, and reviews the days that
  fell short.
- **Payments** go through your own Stripe Connect account: the card is held when an order is sent and
  charged when the owner accepts. Screens report what they played. A day with 95% or more delivered
  settles by itself; a shorter one goes to the operator, who confirms the refund.
- **People in front of the screen** stay anonymous. An owner's member app can give coupons for scans
  without telling Promoreel who the member is.

![The ad editor: a QR code placed on a video, shown for the whole clip, with its link, position, timing and where it shows in the side panel](docs/images/editor.png)

The pages are in English and Japanese. Amounts are in one currency per installation: JPY, USD, EUR,
GBP, KRW, CNY or TWD.

![An owner's sales calendar: three kinds of hours, and what is sold and free on each day](docs/images/slot.png)

**Status:** early. There is no stable release or prebuilt image yet, so you build it from source, and
things will change.

## Quick start

You need [uv](https://docs.astral.sh/uv/), Node 22 or later, and Postgres 15 or later (Docker runs
one below).

Clone Promoreel and Cuelay **side by side**, and build the editor and players:

```sh
git clone https://github.com/promovolve/promoreel.git
git clone https://github.com/promovolve/cuelay.git
npm --prefix cuelay ci
npm --prefix promoreel/design ci
npm --prefix promoreel/design run build
```

Start a database and the app:

```sh
docker run -d --name promoreel-db -p 127.0.0.1:5432:5432 \
  -e POSTGRES_PASSWORD=promoreel -e POSTGRES_DB=promoreel postgres:17

cd promoreel
export PROMOREEL_DATABASE_URL=postgresql://postgres:promoreel@localhost:5432/promoreel
export PROMOREEL_ORIGIN=http://localhost:8140
uv run uvicorn --factory promoreel.app:from_env --port 8140
```

Open <http://localhost:8140> in Chrome. The first page asks for the setup code, which the app
prints in its log when it starts, then the site's name, your email, the currency and the timezone,
and makes your passkey. The currency and timezone can't be changed later.
Use `localhost`, not `127.0.0.1`: passkeys don't work on an IP address.

Then, to see something play:

1. Press **Owner** at the top right. **Getting started** opens: choose **Screens**, add a venue, then
   make a slot.
2. Open <http://localhost:8140/screen> in another window: it shows a code. On **Getting started**,
   press **No phone? Enter the TV's code here**, enter that code and a name for the screen, and press
   **Save**.
3. Choose **Back to the operator** in the account menu (the button with your organisation's name or
   your email), and approve the slot under **Slots**.
4. Press **Owner** again, make a video under **Videos**, press **Put on screens** in its editor, and
   add it on the slot's **Programme** tab.

**Help** in the menu explains every page for the side you are on.

## Running it for real

| Setting | |
| --- | --- |
| `PROMOREEL_DATABASE_URL` | Required. Migrations run at startup. |
| `PROMOREEL_ORIGIN` | Required. The address browsers use: `https://…` anywhere but `localhost`. Passkeys belong to its host name, so changing that means new passkeys. |
| `PROMOREEL_MEDIA_DIR` | Where uploaded files are kept (default `media`), unless R2 is set. |
| `PROMOREEL_STRIPE_SECRET_KEY` | Turns on cards and payouts: [docs/payments.md](docs/payments.md). Without it, advertisers can't send paid orders. |
| `PROMOREEL_R2_ACCOUNT_ID`, `_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY`, `_BUCKET`, `_PUBLIC_URL` | Keep uploads on Cloudflare R2. Set all five or none. |
| `PROMOREEL_SCAN_ORIGIN` | Where phones open QR links, if not `PROMOREEL_ORIGIN`. |
| `PROMOREEL_SETUP_TOKEN` | The setup code the first page asks for. Without it each process makes its own and logs it, so set it when running more than one (on Kubernetes, in the Secret `promoreel-setup`). |
| `PROMOREEL_ADDRESS_DATA` | Where the venue form looks addresses up: your own copy of [Geolonia's address files](https://github.com/geolonia/japanese-addresses-v2) (`…/api/ja`, or a path on this host). Default: Geolonia's public server, which it advises against for commercial use. |

- **Run one uvicorn worker.** Sign-ins and screen connections live in its memory. To run several
  processes, use a Kubernetes cluster: [deploy/k8s](deploy/k8s) is an example for Docker Desktop, and
  [docs/k8s-trial.md](docs/k8s-trial.md) describes it. The pods talk to each other over mutual
  TLS: run `dev/cluster-tls.sh CONTEXT NAMESPACE` once before the first deploy.
- **Connect as a role that owns the database**, not a superuser.
- **Behind a reverse proxy**, add `--proxy-headers --forwarded-allow-ips=PROXY_IP`. Otherwise every
  visitor and screen seems to have the proxy's address, which breaks sign-in limits and each screen's
  allowed addresses.
- **A screen** is any device with a current Chrome-based browser, such as a streaming stick or a small
  PC. A TV's built-in browser won't do. Reload the screens after you deploy a new version.
- **A lost passkey:** `uv run python -m promoreel link EMAIL` prints a new sign-in link.
  `operator EMAIL` makes another operator, as does **Make operator** on your own organisation's page.

An R2 bucket needs three rules:

- CORS: `PUT` with the `Content-Type` header, from `PROMOREEL_ORIGIN`
- CORS: `GET` and `HEAD` from any origin (`*`)
- Lifecycle: delete objects under `uploads/` after 1 day, because uploads arrive there unchecked

## Documentation

- [How it all connects](docs/architecture.md): the cluster, its actors and the services around them
- [Connecting an owner's member app](docs/owner-integration.md): coupons, surveys and the till
- [Payments](docs/payments.md) and [checking them in a Stripe sandbox](docs/stripe-playbook.md)
- [When ads play](docs/ad-loop.md): the loop a screen plays, and the owner's share of it
- [Where a QR scan goes](docs/qr-scan-flows.md)
- [Using an iPad as a screen](docs/ipad-screens.md): its settings, and what to do when videos freeze
- [What is kept and removed](docs/data-retention.md) when an organisation leaves

## Development

Use Python 3.12: the test database comes from the `pgserver` package, which has no wheels for later
versions.

```sh
uv sync --extra dev
eval "$(dev/pg.sh)"          # a throwaway Postgres in .pg/; sets PROMOREEL_TEST_DATABASE_URL
dev/check.sh                 # ruff, pyright, pytest
npm --prefix design test     # the editor plugin, screens and widgets
npm --prefix design run typecheck
```

`dev/demo.sh --video ANY.mp4` starts a seeded market on <http://localhost:8140>, with a stand-in for
an owner's member site on port 8142, and prints a sign-in link for each role. It needs `ffprobe`. With
Stripe sandbox settings it also seeds paid campaigns; see the top of `dev/demo.py`.

**Testing with a phone** needs https and a host name the phone can reach. With
[mkcert](https://github.com/FiloSottile/mkcert) on a Mac, where `NAME` is what
`scutil --get LocalHostName` prints:

```sh
mkcert -cert-file cert.pem -key-file key.pem NAME.local localhost
PROMOREEL_ORIGIN=https://NAME.local:8141 uv run uvicorn --factory promoreel.app:from_env \
  --host 0.0.0.0 --port 8141 --ssl-certfile cert.pem --ssl-keyfile key.pem
```

The phone must trust mkcert's root certificate (`rootCA.pem` in the folder `mkcert -CAROOT` prints).

## Licence

Promoreel is licensed under the GNU Affero General Public License v3.0 only (AGPL-3.0-only; see
[LICENSE](LICENSE)): anyone may run it, and anyone who offers a modified Promoreel to others over a
network must offer them its source. Cuelay, which makes and plays the ads, is under Apache-2.0. The
name "Promoreel" is not licensed: a fork must use another name.

The venue maps load their tiles from 国土地理院 (the Geospatial Information Authority of Japan). The bundled
browser libraries' licences are served at `/static/design/licenses.md`.

The venue search's stations (`src/promoreel/static/stations.json`) come from 「国土数値情報（鉄道データ）」 by the
Ministry of Land, Infrastructure, Transport and Tourism (2025 edition, CC BY 4.0,
<https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2025.html>), edited by `dev/stations.py`.
