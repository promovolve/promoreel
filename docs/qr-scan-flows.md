# Where a QR scan goes

Every scan starts the same way: the phone opens the screen's short link `/q/<code>`, and Promoreel
counts the scan. Where the phone goes next is decided by the placement, never by the creative:
today by the slot (a slot with a retailer sends it to the retailer's page, offer or not); with
the proposal, also by the booking (`--survey`).

## 1. Today: a slot without a retailer

The scan goes to the brand's page.

```mermaid
sequenceDiagram
    participant Screen as Store screen
    participant Promoreel
    participant Phone
    participant Brand as Brand's page

    Screen->>Promoreel: GET /screen/state (pairing token in a header)
    Promoreel-->>Screen: today's ads, each QR link rewritten to /q/CODE<br/>(one code per booking, screen and destination)
    Phone->>Promoreel: scan → GET /q/CODE
    Promoreel->>Promoreel: count the scan: a scans row (code, random scan id, time)
    Promoreel-->>Phone: 302 to the QR's own URL, else the ad's click-through<br/>(404 for an unknown code)
    Phone->>Brand: open
```

## 2. Today: a slot with a retailer

The scan goes to the retailer's scan page. The retailer's server claims it for the logged-in
member; the booking's `--offer` decides whether a coupon comes back.

```mermaid
sequenceDiagram
    participant Screen as Store screen
    participant Promoreel
    participant Phone
    participant Retailer as Retailer's site

    Screen->>Promoreel: GET /screen/state (pairing token in a header)
    Promoreel-->>Screen: today's ads, each QR link rewritten to /q/CODE
    Screen->>Promoreel: GET /screen/events (stays open)
    Phone->>Promoreel: scan → GET /q/CODE
    Promoreel->>Promoreel: count the scan
    Promoreel-->>Phone: 302 to the retailer's scan page ?scan=SCAN_ID
    Phone->>Retailer: GET scan page ?scan=SCAN_ID
    alt shopper is logged in at the retailer
        Retailer->>Promoreel: POST /owner/v1/scans/SCAN_ID/member<br/>Bearer KEY, the member's opaque token
        Promoreel->>Promoreel: over 15 min → 410, claimed by another token → 409,<br/>same token on this scan → the same answer again
        Promoreel->>Promoreel: hash the token with the booking, under a lock:<br/>first claim issues a coupon, a repeat gets the same one
        Promoreel-->>Retailer: booking, offer, brand's link, coupon (null without an offer)
        Promoreel-)Promoreel: on commit, a Postgres notification
        Promoreel-)Screen: "scanned" event (booking, age) on this screen's stream
        Screen->>Screen: the ad's reply layer ("Coupon sent ✓"),<br/>only if that ad is still playing
        Retailer-->>Phone: coupon page (code, valid until, the brand's link)
    else not logged in
        Retailer->>Promoreel: GET /owner/v1/scans/SCAN_ID (Bearer KEY)
        Promoreel-->>Retailer: booking, brand's link
        Retailer-->>Phone: "Log in to get this offer" + the brand's link
    end
```

## 3. Proposed: a booking with `--survey`

The scan goes to Promoreel's own survey page, which shows the ad's question card.

```mermaid
sequenceDiagram
    participant Screen as Store screen
    participant Promoreel
    participant Phone
    participant Brand as Brand's page

    Screen->>Promoreel: GET /screen/state (pairing token in a header)
    Promoreel-->>Screen: ads, QR = /q/CODE
    Phone->>Promoreel: scan → GET /q/CODE
    Promoreel->>Promoreel: count the scan
    Promoreel-->>Phone: 302 to /s/SCAN_ID
    Phone->>Promoreel: GET /s/SCAN_ID
    Promoreel-->>Phone: the card's question and choices (no cookie)
    Phone->>Promoreel: tap → POST /s/SCAN_ID with the choice
    Promoreel->>Promoreel: record answer (booking, card, choice, time), mark the scan answered
    Promoreel-->>Phone: "Thanks!" + "Visit BRAND →"
    opt shopper taps the link
        Phone->>Brand: open
    end
    Note over Promoreel,Phone: reload of an answered scan → "Thanks!" again<br/>scan over 15 min old → "This survey has closed"
```

## Compared

- **Same start:** all three count the same scan; they differ only in where the phone goes next.
- **Survey vs brand link:** the survey adds one stop, Promoreel's page, before the brand's.
- **Survey vs coupon:** no retailer, no login, no member token, so an answer is never tied to a
  person. A booking is one or the other: `--survey` with `--offer` is refused.
- **Screen:** the survey sends the screen nothing (no "Thanks" reply there).
