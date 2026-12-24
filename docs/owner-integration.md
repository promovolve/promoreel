# Connecting an owner's member app

What an owner's developers need is on the site itself, public, in Japanese and English:

- **Guide**: `/developers` (`src/promoreel/templates/help/developers.{ja,en}.html`)
- **Spec**: `/static/owner-api.json`, OpenAPI 3.1 (`src/promoreel/static/owner-api.json`)

This page is for people working on Promoreel. [QR scan flows](qr-scan-flows.md) draws the calls.

## Where it is

- `routes_owner.py`: the API, under `/owner/v1/`. `scans.py`: claims and answers. `coupons.py`:
  codes, checks and uses. `integrations.py`: keys and the scan page.
- `dev/owner.py`: Test mart, a working stand-in for an owner's site and till.
- The spec is written by hand, as the routes read the body themselves. `tests/owner_spec.py`
  checks every reply in `tests/test_owner_routes.py` against it, and that the spec has every
  route and the guide every code. Change the route, the spec and both guides together.

## What it promises

- Promoreel never learns who the member is: it keeps only a hash of the owner's token, per booking.
- Every error is `{"error": text, "code": code}`. Every call is safe to retry.
- One owner makes at most 1,200 calls a minute.
- After a rotation the old key works for 24 hours, unless it is stopped.
- Turning the integration on or off is refused while the owner's slots have bookings running.
- Survey answers beside coupon uses show only once every choice reaches a minimum count and the
  campaign is final.
- A refunded use can be undone until the booking's figures are final (`answers.FINAL_AFTER`).
- Within version 1, fields and codes are only added. Anything else is `/owner/v2/`.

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
4. Press **Use at the till**: Test mart checks the coupon, reports the use and shows the result.
5. The counts appear at once on the slot's report (Demo Drug) and the IO's report (Demo Foods).

Or call the API directly with the key:

```sh
K=<owner key>; S=<scan id>
curl -s -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"member":"test-member-1"}' http://localhost:8140/owner/v1/scans/$S/member
curl -s -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"uses":[{"code":"<coupon code>","at":"'"$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"'"}]}' \
  http://localhost:8140/owner/v1/coupons/used
```
