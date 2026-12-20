# Payments (Stripe)

Money moves through Stripe Connect; Promoreel keeps no ledger or balance, and Stripe is the record.
Each retailer is the seller on its own Stripe account, a brand pays by card, and the operator's fee
is taken from each payment as Stripe's application fee. The card number never reaches Promoreel.

Everything that talks to Stripe is in `src/promoreel/payments.py`.

## Turning it on (each operator)

Every operator runs its own Stripe account (the platform): brands' cards belong to it, retailers'
accounts connect to it, and its fee goes to it.

1. Make a Stripe account, turn on Connect, and work in its **sandbox** first.
2. Make a **restricted key** (Developers → API keys → Create restricted key) with only what
   `payments.py` calls, which is every resource below:

   | Resource | Access | Used for |
   | --- | --- | --- |
   | Customers | Write | a brand's customer |
   | Checkout Sessions | Write | the card page; reading what it saved |
   | SetupIntents | Read | the saved card, read with the page |
   | PaymentMethods | Write | cloning a brand's card onto a retailer's account (Read for the saved card); the demo's test card |
   | Accounts (v1 and v2 Core Accounts) | Write | making a retailer's account, setting it to manual payouts, reading what it can do and the platform's country |
   | Account Links (v2) | Write | the retailer's onboarding page |
   | PaymentIntents | Write | hold, capture, cancel, and reading one back |
   | Charges | Read | the capture's application fee |
   | Refunds | Write | refunding a day's charge |
   | Application fees | Write | refunding a day's share of the fee |
   | Balance | Read | a retailer's available balance |
   | Payouts | Write | paying a retailer out |

   The calls on a retailer's account (clone, hold, capture, cancel, charge refunds, balance and
   payouts) need the key to act on connected accounts. A restricted key that leaks can do only
   this. A full secret key (`sk_…`) works too.
3. Under Settings → Payment methods, keep **Cards** on.
4. Set the key where the server runs, never in the repo (`.env` is git-ignored):

   ```sh
   export PROMOREEL_STRIPE_SECRET_KEY=rk_test_…
   ```

   Unset, Promoreel takes no cards: no brand can add a card, no retailer can set up an account, and
   an IO that holds money can't be sent, accepted, declined or withdrawn (a hold with no key to
   release it is refused, never dropped). A live key (`…_live_…`) with an `PROMOREEL_ORIGIN` that
   isn't `https://` is a startup error.
5. Sign in as a brand's admin, open Wallet and press **Add a card**. In the sandbox use Stripe's
   test cards: `4242 4242 4242 4242` (any future date, any CVC), or `4000 0027 6000 3184` to see
   3-D Secure. A retailer's admin opens Earnings and sets up its account on Stripe's page.

## The flow

1. **Card.** A brand saves its card on Stripe's page (below).
2. **Retailer account.** A retailer's admin sets up a Stripe account (full dashboard; Stripe
   collects its own fees from the retailer and bears losses). Promoreel sets it to **manual
   payouts** before the onboarding link, so only Promoreel pays it out and the reserve holds. Until
   it can take charges, its paid lines can't be sent.
3. **Send holds.** The IO's total is held on the brand's card: the card is cloned onto the
   retailer's account and charged with manual capture. A declined card stops the send. The reply
   deadline is at most 144 hours, inside a card hold's about 7 days.
4. **Accept captures.** The hold is charged, with the sum of the IO's day fees as the application
   fee, so Stripe's fee equals the fees Promoreel shows. Declining, expiry or withdrawing a pending
   IO cancels the hold.
5. **Days that go back to the brand.** A decided day (withdrawal of an accepted IO, a line cancel,
   a review decision) is refunded after the decision commits, by `settlement.refund_owed`: first
   `released` of that day on the charge, then `fee - fee_part` of the application fee. The two are
   separate calls, each stored when made, so one that keeps failing never refunds the other again.
   A refund Stripe refuses is owed and retried on the next sweep. A day paid in full moves nothing.
6. **Payouts.** Each sweep, after `refund_owed`, `settlement.pay_out` pays each retailer whose
   account can be paid out its available JPY balance minus a reserve: `amount - fee` of its
   waiting days on accepted IOs, plus `released` of decided days whose charge refund is still
   owed. It is recorded and shown on Earnings; Stripe's own card fees come out of the balance. A
   retailer failing doesn't stop the others; it waits for the next sweep.

Every Stripe write carries an idempotency key built from Promoreel ids, so a retry makes nothing
twice.

## How a card is saved

```mermaid
sequenceDiagram
    participant Admin as Brand admin's browser
    participant Promoreel
    participant Stripe

    Admin->>Promoreel: POST /wallet/card (same origin only)
    Promoreel->>Stripe: customer (once per brand), then a setup page for it
    Promoreel-->>Admin: 303 to Stripe's page (lapses in 30 minutes)
    Admin->>Stripe: card number, 3-D Secure if the bank asks
    Stripe-->>Admin: 303 to /wallet/card?session=cs_…
    Admin->>Promoreel: GET /wallet/card?session=cs_…
    Promoreel->>Stripe: that page, with the card it saved
    Promoreel-->>Admin: 303 to /wallet: "Card: VISA ••••4242"
```

## What protects it

| Risk | What stops it |
| --- | --- |
| Promoreel leaks card numbers | It never has them: the card is typed on Stripe's page, so Promoreel stays out of card-data (PCI) scope beyond Stripe's hosted-page level |
| Someone else changes a brand's card | Only the brand's admins can start or finish a change; members see the card only; staff viewing the brand can change nothing |
| Another site starts a change | `POST /wallet/card` takes only Promoreel's own origin |
| A forged or someone else's return link | The return must name the page this brand was last sent to, and Stripe must confirm that page finished, in setup mode, for this brand's customer and this brand |
| A return replayed later | A page saves once; its id is used up, and starting again makes the earlier page worthless |
| A stale page | Stripe's page lapses in 30 minutes |
| A double press | Stripe's customer is made with an idempotency key, so a brand has one |
| The key | Read only from the environment; checked at startup; a live key needs https |
| Errors | Stripe's failures show "Couldn't reach Stripe" and save nothing; the log keeps the error's type and Stripe's request id, not the card or the key |

## What Promoreel keeps

`brand_cards`, one row per brand: Stripe's customer id, the saved card's payment-method id, the
card's brand and last 4 digits, who changed it and when, and the id of the page last sent to.
`retailer_accounts`: the retailer's Stripe account and whether it can take charges and payouts.
Each IO keeps its PaymentIntent, account and application fee; each day its refund ids; payouts are
listed in `stripe_payouts`. No card number, expiry, CVC or holder name.

## Accepted risks

- A retailer with the full dashboard can change its own payout schedule; a refund that finds the
  balance short still goes through, and Stripe recovers it (Stripe bears losses).
- A hold Stripe made just before the database rolls back is left to lapse; the next attempt
  reuses it through the same idempotency key.
