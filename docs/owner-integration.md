# Connecting an owner's member app

This guide is for an owner's developers. It covers connecting the owner's member site or app
to Promoreel, so that a member who scans a QR code on the owner's screens gets the advertiser's
coupon, answers its survey, and has the coupon counted when it is used at the till.

Promoreel never learns who the member is. The owner's server tells Promoreel only an opaque token
per member, and Promoreel stores only a hash of it per booking.

The code is in `src/promoreel/routes_owner.py` (the API), `scans.py` (claims and answers) and
`coupons.py` (codes and uses). `dev/owner.py` is a working stand-in for an owner's site, in
about 280 lines.

## What the owner builds

1. **A scan page** on its own site, for example `https://mart.example/scan`. Promoreel sends the
   member's phone there with `?scan=SCAN_ID` added.
2. **Server-side calls** to Promoreel's API from that page's backend. The key never goes to the
   phone or the browser. The API has no CORS, so a browser can't call it anyway.
3. **Coupon reporting from the till**: when a coupon is used, the owner's server reports it.

Without the integration, a scan on the owner's screens goes straight to the advertiser's page, and
the booking can't carry a coupon ("No coupon here" on Book).

## Turning it on

An admin of the owner opens **Settings → Integration** (`/settings/integration`), enters:

- **Scan page URL**: http or https, with no `#fragment`. It may already have a query string;
  Promoreel adds `&scan=…` in that case.
- **Currency**: the till's currency (JPY, USD, EUR, GBP, KRW, CNY or TWD). Coupon uses in any
  other currency are refused, so totals never mix.

and presses **Turn on**. The page shows the **API key** once, and the **API base URL**. Store
the key in the server's secrets. If it is lost or leaks, **Rotate key** makes a new one, also
shown once, and the old one stops working at once. The scan page URL can be changed there too.

Turning it on is refused while the owner's slots have bookings running. The page says to ask
the operator.

Every call sends the key as `Authorization: Bearer <key>` and JSON bodies with
`Content-Type: application/json`. An unknown key gets `401 {"error": "Unknown owner key."}`.

## Flow 1: a logged-in member scans a coupon booking

```mermaid
sequenceDiagram
    participant Phone
    participant E as Promoreel
    participant RS as Owner's server
    participant Screen as Venue screen

    Phone->>E: scan QR, GET /q/CODE
    E->>E: count the scan
    E-->>Phone: 302 to the scan page ?scan=SCAN_ID
    Phone->>RS: GET /scan?scan=SCAN_ID (member logged in)
    RS->>E: POST /owner/scans/SCAN_ID/member {"member": TOKEN}
    E->>E: first claim of this member in this booking issues a coupon
    E-->>RS: booking, offer, destination, coupon
    E-)Screen: "scanned" event, the ad shows its reply ("Coupon sent ✓")
    RS-->>Phone: coupon page (code, valid until, link to the advertiser)
```

**Request**

```http
POST /owner/scans/Xq3…/member
Authorization: Bearer <key>
Content-Type: application/json

{"member": "9f2c4e…"}
```

`member` is 1 to 128 characters. It must be **the same string for the same member on every
scan**, and must **not** be the member's ID, email or anything that identifies them. A keyed
hash works: `HMAC(secret, member_id)`. (`dev/owner.py` has no members: it gives each phone a random
token in a cookie.) Promoreel hashes it again with
the booking, so the same member can't be linked across bookings.

**Reply** `200`

```json
{
  "booking": "5b0e…",
  "offer": {"title": "10% off Pocky", "code": "POCKY10"},
  "destination": "https://advertiser.example/pocky",
  "coupon": {"code": "POCKY10-7K3F9Q", "until": "2026-12-15T10:21:04.512+00:00"}
}
```

- `offer` is `null` when the booking has no coupon. `coupon` is then `null` too, and the page
  just thanks the member and links to the advertiser.
- `offer.code` is the advertiser's code, or `null`.
- `coupon.code` is the advertiser's code, a hyphen, and 6 characters (no 0, O, 1 or I, so it reads
  out at a till). Without an advertiser code, it's just the 6 characters. Every member gets their own.
- `coupon.until` is the claim time plus the advertiser's "Days valid" (1 to 365, 14 by default).
- `destination` is the advertiser's page: show it as a link.

**Repeat scans.** The same member scanning the same booking again, on any screen, gets **the
coupon they already have**, and is counted as one member. Sending the same token for the same
scan again just returns the same reply, so a server that lost a reply can retry.

## Flow 2: a member who isn't logged in

```mermaid
sequenceDiagram
    participant Phone
    participant E as Promoreel
    participant RS as Owner's server

    Phone->>E: scan QR, GET /q/CODE
    E-->>Phone: 302 to the scan page ?scan=SCAN_ID
    Phone->>RS: GET /scan?scan=SCAN_ID (not logged in)
    RS->>E: GET /owner/scans/SCAN_ID
    E-->>RS: booking, destination
    RS-->>Phone: "Log in to get this offer" + link to the advertiser
```

**Reply** `200`

```json
{"booking": "5b0e…", "destination": "https://advertiser.example/pocky"}
```

This claims nothing and issues nothing. After logging in, the member scans again. The scan id
in the URL may also be kept through the login and claimed afterwards, within 15 minutes of the
scan.

## Flow 3: a survey booking (answer, then the coupon)

In an owner's slot, a survey always comes with a coupon: the coupon is the reward for
answering. The questions are the question cards in the advertiser's ad.

```mermaid
sequenceDiagram
    participant Phone
    participant E as Promoreel
    participant RS as Owner's server
    participant Screen as Venue screen

    Phone->>RS: GET /scan?scan=SCAN_ID (member logged in)
    RS->>E: POST /owner/scans/SCAN_ID/member {"member": TOKEN}
    E-->>RS: offer, destination, coupon null, questions
    RS-->>Phone: the questions
    Phone->>RS: the member's choices
    RS->>E: POST /owner/scans/SCAN_ID/answers {"member": TOKEN, "answers": {...}}
    E->>E: store the answers, issue the coupon
    E-->>RS: coupon, questions []
    E-)Screen: "scanned" event
    RS-->>Phone: coupon page
```

The claim's reply carries `questions`:

```json
{
  "booking": "5b0e…",
  "offer": {"title": "10% off Pocky", "code": "POCKY10"},
  "destination": "https://advertiser.example/pocky",
  "coupon": null,
  "questions": [
    {"card": "q1", "text": "How often do you buy Pocky?", "choices": ["Weekly", "Monthly", "Rarely"]}
  ]
}
```

Send the answers, one per card, each the chosen position counted from 1, as a string:

```http
POST /owner/scans/Xq3…/answers
Authorization: Bearer <key>
Content-Type: application/json

{"member": "9f2c4e…", "answers": {"q1": "2"}}
```

The reply is the claim's shape, with the coupon and `"questions": []`.

- The answers must cover **exactly** the cards asked. Otherwise the reply is `400`, with a message
  naming the cards or the allowed choices. Show the questions again with it.
- Retrying either call on a scan the member already answered returns their coupon again,
  whatever the scan's age, with `questions: []`. A **new** scan by a member who answered before
  gets their coupon without the questions.
- `questions` is absent (not just empty) on a booking without a survey.

## Flow 4: the coupon is used at the till

```mermaid
sequenceDiagram
    participant Till
    participant RS as Owner's server
    participant E as Promoreel

    Till->>RS: coupon POCKY10-7K3F9Q taken, ¥480
    RS->>E: POST /owner/coupons/used {"uses": [...]}
    E-->>RS: one result per use
    Note over E: the advertiser's deal page shows uses and the till amount
```

```http
POST /owner/coupons/used
Authorization: Bearer <key>
Content-Type: application/json

{"uses": [
  {"code": "POCKY10-7K3F9Q", "at": "2026-12-03T18:05:00+09:00", "amount": 480, "currency": "JPY"}
]}
```

- `uses`: 1 to 1,000 per call. Report as each use happens, or in batches.
- `code`: as typed or scanned. Spaces are removed and letters upper-cased before matching.
- `at`: when the till took it, ISO 8601 **with an offset**. It must fall between the coupon's
  claim and now, give or take 5 minutes of clock skew.
- `amount`: optional, the purchase total in the currency's **minor units** (yen for JPY, cents
  for USD), an integer from 0 to below 10¹².
- `currency`: optional. When sent, it must be the one set on the integration page.

**Reply** `200`, one result per use, in order:

```json
{"results": [{"code": "POCKY10-7K3F9Q", "result": "counted"}]}
```

| Result | Meaning | What to do |
| --- | --- | --- |
| `counted` | Recorded | Nothing |
| `already counted` | This exact use (same time and amount) was reported before | Nothing: safe to retry |
| `used before` | The code was used already, with a different time or amount. The first report stands | Refuse at the till if checked before taking it |
| `expired` | `at` is after the coupon's `until` | Don't honour it |
| `unknown` | No such code at this owner | Don't honour it |
| `wrong currency` | `currency` isn't the integration's | Fix the till's setting |
| `bad` | Malformed: no code, `at` without an offset or outside the window, an amount that isn't a whole number | Fix the report |

Whether the till honours a coupon is the owner's decision. Promoreel only counts the uses for
the advertiser's report. What the coupon gives ("10% off") and who bears the discount are agreed
between the advertiser and the owner. Promoreel doesn't move that money.

## Errors

Every error is JSON: `{"error": "<message>"}`.

| Status | When | Message |
| --- | --- | --- |
| 400 | Body isn't `{"member": "<1 to 128 characters>"}` | `The body must be {"member": …}.` |
| 400 | Answers body malformed or not matching the questions | names the cards or the allowed choices |
| 400 | `uses` missing, empty or over 1,000 | `The body must be {"uses": [1 to 1000 uses]}.` |
| 401 | Missing or unknown key | `Unknown owner key.` |
| 404 | No such scan, or a scan of **another owner's** screens | `No such scan.` |
| 409 | Another member's token already claimed this scan | `This scan was already claimed.` |
| 409 | Answers for a scan this member didn't claim, or a booking with no survey | `This scan was not claimed by this member.` / `This scan's booking asks no question.` |
| 410 | The scan is more than 15 minutes old and not yet claimed or answered | `This scan is more than 15 minutes old.` |

A 409 or 410 usually means a shared or old link. Tell the member to scan the screen again.

## Rules that keep members anonymous

- The token is opaque and stable per member, and never their ID.
- The key stays on the server. The scan page never calls Promoreel from the browser.
- The scan id is single-use: one member claims it, within 15 minutes.
- Promoreel shows the advertiser counts, not people. Coupon uses broken down by survey answer appear
  only once every choice reaches a minimum count (k-anonymity) and the campaign is final.

## Trying it locally

`dev/demo.sh` runs Promoreel on `http://localhost:8140` and `dev/owner.py` (a "Test mart" where
each phone is a member of its own) on `:8142`, already connected. The owner key is in
`.demo/<database>/seed.txt`.

```sh
dev/demo.sh --video PATH.mp4    # first run: seeds its own database
```

1. Pair the test screen: open `http://localhost:8140/screen` and enter the pairing code
   `demo.sh` printed. Once it has loaded its ads, each QR code has a short link.
2. Scan the QR with a phone on the same Wi-Fi, or open the link by hand. To find a link:

   ```sh
   B=$(uv run python -c "import pgserver, pathlib; print(pathlib.Path(pgserver.__file__).parent / 'pginstall' / 'bin')")
   "$B/psql" "postgresql://postgres@/promoreel_meeting?host=/tmp&port=54330" \
     -c "select code, booking_id from short_links"
   curl -si http://localhost:8140/q/<code> | grep -i location   # …/scan?scan=<scan id>
   ```

3. Open that Location: Test mart claims it and shows the coupon (or the questions first, for a
   survey booking). Add `&signed_out=1` to see the logged-out page.
4. Press **Use at the till**: Test mart reports the use and shows the result.
5. The counts appear at once on the slot's report (Demo Drug) and the IO's report (Demo Foods).

Or call the API directly with the key:

```sh
K=<owner key>; S=<scan id>
curl -s -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"member":"test-member-1"}' http://localhost:8140/owner/scans/$S/member
curl -s -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"uses":[{"code":"<coupon code>","at":"'"$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"'"}]}' \
  http://localhost:8140/owner/coupons/used
```

## Checklist for an owner going live

- [ ] The scan page handles `?scan=` for both logged-in and logged-out members
- [ ] The member token is a keyed hash, stable per member, never an ID
- [ ] The key is only on the server, and the team knows how to rotate it
- [ ] A survey booking shows the questions and posts the answers
- [ ] 409 and 410 tell the member to scan again
- [ ] The till (or the server behind it) reports uses with `at` and an offset
- [ ] `used before`, `expired` and `unknown` are handled at the till
- [ ] A test scan through to "counted" works against the live Promoreel
