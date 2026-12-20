# Verifying the Stripe integration

A run-through for a developer to confirm, in a Stripe **sandbox**, that money moves the way
[payments.md](payments.md) says. Each scenario has its sequence, what to do, and what to check
in Promoreel's database and in the Stripe Dashboard. Every Stripe call is in
`src/promoreel/payments.py`; the timed parts run in the app's sweep (`src/promoreel/app.py`).

Work through the scenarios in order: each one leaves the state the next one needs.

## 0. Before you start

1. The automated tests use a stand-in for Stripe (`tests/fake_stripe.py`) and must pass first:

   ```sh
   eval "$(dev/pg.sh)"
   uv run pytest -q tests/test_payments.py tests/test_owner_accounts.py \
     tests/test_ios.py tests/test_payouts.py tests/test_settlement.py
   ```

2. A sandbox restricted key with the permissions in [payments.md](payments.md) is in `.env` as
   `PROMOREEL_STRIPE_SECRET_KEY=rk_test_…`. Never a live key here.
3. Run the app on a database of its own, not one you want to keep. Note its
   `PROMOREEL_DATABASE_URL`: the checks below are `psql` queries against it.
4. Have three users ready: an advertiser admin, an owner admin, and the operator. Use one browser
   profile each.
5. **The sweep** runs every 5 minutes, once the app has been up 5 minutes. In order, it expires
   overdue IOs, pays the days that have passed, refunds what is owed, re-reads owner accounts
   that aren't ready yet, and then pays owners out. Where a step says "after a sweep", wait
   for the next run.

Stripe's test cards used below (see [Stripe's testing page](https://docs.stripe.com/testing)):

| Card | What it does |
| --- | --- |
| `4242 4242 4242 4242` | Works |
| `4000 0000 0000 0077` | Works, and the money is available at once (needed for payouts) |
| `4000 0000 0000 0341` | Saves, but every charge is declined |
| `4000 0025 0000 3155` | Asks for 3-D Secure when saved, then charges off-session without it |

## 1. An owner sets up its Stripe account

```mermaid
sequenceDiagram
    participant R as Owner admin
    participant E as Promoreel
    participant S as Stripe

    R->>E: POST /payable/stripe ("Set up Stripe")
    E->>S: v1 accounts.retrieve_current (the platform's country)
    E->>S: v2 accounts.create (key promoreel-account-{org})
    E->>S: v1 accounts.update: payout schedule manual (key promoreel-account-{org}-manual)
    E->>E: owner_accounts row (charges=false, payouts=false)
    E->>S: v2 account_links.create
    E-->>R: 303 to Stripe's onboarding
    R->>S: business details and bank account (test data)
    S-->>R: 303 to /payable/stripe
    R->>E: GET /payable/stripe
    E->>S: v1 accounts.retrieve
    E->>E: set charges, payouts
    E-->>R: 303 to /payable: "Stripe: ready"
    Note over E,S: Each sweep re-reads every account not yet ready for both
```

**Do:** as the owner admin, open Earnings and press **Set up Stripe**. Complete onboarding
with Stripe's sandbox test data.

**Check:**
- Earnings says "Stripe: ready", and the owner's home no longer shows "Set up Stripe to sell".
- `select account, charges, payouts, checked_at from owner_accounts;` shows `charges` and
  `payouts` true.
- In the Dashboard (Connect → that account), **Payout schedule is Manual**. If it is daily,
  payouts would bypass Promoreel's reserve: stop and report it.
- Pressing **Set up Stripe** twice creates only one connected account.
- If `payouts` is still false after onboarding, it should turn true after a sweep, once Stripe
  enables payouts.

## 2. An advertiser saves its card

```mermaid
sequenceDiagram
    participant B as Advertiser admin
    participant E as Promoreel
    participant S as Stripe

    B->>E: POST /wallet/card ("Add a card")
    E->>S: customers.create (once per advertiser, key promoreel-customer-{org})
    E->>S: checkout.sessions.create (setup mode, lapses in 30 min)
    E-->>B: 303 to Stripe's page
    B->>S: card number, 3-D Secure if asked
    S-->>B: 303 to /wallet/card?session=cs_…
    B->>E: GET /wallet/card?session=cs_…
    E->>S: checkout.sessions.retrieve (expand the saved card)
    E->>E: advertiser_cards: customer, payment method, advertiser, last 4
    E-->>B: 303 to /wallet: "Card: VISA ••••4242"
```

**Do:** as the advertiser admin, open Wallet → **Add a card**, and use `4242 4242 4242 4242`.

**Check:**
- Wallet shows the card's brand and last 4 digits.
- `select customer, payment_method, advertiser, last4 from advertiser_cards;` has no card number or expiry
  (there is no column for them).
- Opening the same `?session=` return link again gives 400 and saves nothing.

## 3. Sending an IO holds the total on the card

```mermaid
sequenceDiagram
    participant B as Advertiser
    participant E as Promoreel
    participant S as Stripe (owner's account)

    B->>E: POST /ios/{io}/send
    E->>E: lock the IO, check card, owner ready (else refuse, no Stripe call)
    E->>S: payment_methods.create: clone the card (key promoreel-io-{io}-{pm}-{total}-clone)
    E->>S: payment_intents.create: total, manual capture, off-session (key …-hold)
    alt card declined or needs the cardholder
        S-->>E: CardError
        E-->>B: "Your card was declined…" (the IO stays a draft, nothing held)
    else held
        S-->>E: PaymentIntent requires_capture
        E->>E: ios.payment_intent, stripe_account, status pending
        E-->>B: the IO, waiting for the owner
    end
```

**Do:** as the advertiser, book a paid line at the owner from scenario 1 and send it.

**Check:**
- `select number, status, payment_intent, stripe_account from ios;` shows `pending` and a `pi_…`.
- In the Dashboard (the connected account → Payments), that payment is **Uncaptured** for the IO's
  total, with metadata `promoreel_io`.
- **Declined card:** change the advertiser's card to `4000 0000 0000 0341` and send a new IO. Promoreel
  shows the decline, the IO stays a draft, and `payment_intent` stays null. Change the card back
  and send again: a fresh attempt goes through.
- **Owner not ready:** with a second owner that hasn't finished onboarding, sending is
  refused with "… can't take payments yet." and no PaymentIntent is created.
- **3-D Secure (must pass before going live):** save `4000 0025 0000 3155` as the advertiser's card
  (authenticate on Stripe's page), then send. The hold must succeed off-session. If it is
  declined as `authentication_required`, the saved authentication doesn't carry over to the
  clone on the owner's account. Under Japan's 3-D Secure rules, real cards would then fail.
  Report it.

## 4. The owner accepts: the card is charged

```mermaid
sequenceDiagram
    participant R as Owner
    participant E as Promoreel
    participant S as Stripe (owner's account)

    R->>E: POST /inbox/{io}/accept
    E->>E: lock the IO, bookings and io_days (each day's amount and fee)
    E->>S: payment_intents.capture, application_fee_amount = Σ day fees (key promoreel-io-{io}-capture)
    alt Stripe unreachable
        E-->>R: "Couldn't reach Stripe. Try again." (everything rolled back, still pending)
    else captured
        S-->>E: charge, application fee fee_…
        E->>E: ios.application_fee, status accepted
        E-->>R: accepted
    end
```

**Do:** as the owner, accept the IO from scenario 3.

**Check:**
- `select status, application_fee from ios;` shows `accepted` and a `fee_…`.
- `select sum(fee) from io_days d join io_lines l on l.id = d.line_id where l.io_id = '<io>';`
  equals the application fee in the Dashboard (platform → Connect → Collected fees) and the fee
  on the IO's deal page.
- The payment on the connected account is now **Succeeded** for the full total.
- With the operator fee set to 0% (Settings), accept another IO: the capture has no application
  fee and `application_fee` is null.

## 5. Decline, expiry, withdrawal: the hold is released

```mermaid
sequenceDiagram
    participant U as Owner, advertiser or the sweep
    participant E as Promoreel
    participant S as Stripe (owner's account)

    U->>E: decline / withdraw a pending IO / deadline passed (sweep)
    E->>E: lock the IO, status declined, withdrawn or expired
    E->>S: payment_intents.cancel (key promoreel-io-{io}-cancel)
    alt already cancelled on Stripe (lapsed, or by the owner)
        S-->>E: unexpected state, status canceled: counts as released
    else Stripe unreachable
        E-->>U: "Couldn't reach Stripe. Try again." (unchanged, the sweep retries expiry)
    end
```

**Do:** send three IOs. The owner declines one, the advertiser withdraws one, and for the third
set the operator's reply deadline to 1 hour (Settings) and wait past it.

**Check:**
- Each payment on the connected account is **Canceled**, and the advertiser's card shows no hold.
- The advertiser's deal page says "The hold of ¥… on your card was released."
- The expired one turns `expired` after a sweep.
- **Cancelled elsewhere:** cancel a pending IO's payment in the Dashboard first, then withdraw it
  in Promoreel. It is withdrawn without an error.

## 6. Days that go back to the advertiser are refunded

```mermaid
sequenceDiagram
    participant O as Operator or advertiser
    participant E as Promoreel
    participant SR as Stripe (owner's account)
    participant SP as Stripe (platform)

    O->>E: line cancel / review decision / withdraw an accepted IO
    E->>E: record each day's decision and commit (no Stripe call yet)
    loop each decided day with money to return (refund_owed, also every sweep)
        E->>SR: refunds.create: released (key promoreel-day-{line}-{day}-refund, metadata line, day)
        E->>E: io_days.refund (committed)
        E->>SP: application_fees.refunds.create: fee − fee_part (key …-fee)
        E->>E: io_days.fee_refund (committed)
    end
    Note over E,SP: A refused call is logged, that step stays owed and the next sweep retries it
```

**Do:** on an accepted IO, as the operator, open the IO (`/op/ios/{io}`) and cancel a line from a
day that hasn't aired yet. Or decide a day under review with a partial release.

**Check:**
- `select day, status, release_pct, refund, fee_refund from io_days order by day;` shows the
  cancelled days with `refund` set, and `fee_refund` set where the fee share is above 0.
- In the Dashboard, the payment shows partial refunds of `amount × release_pct ÷ 100` per day,
  each with metadata `promoreel_line` and `promoreel_day`.
- The platform's collected fee shows fee refunds of `fee − fee × (100 − release_pct) ÷ 100`.
- The advertiser's deal page shows "Refunded so far" with the same total.
- **Retry:** cut the network (or revoke the key's Refunds permission) and cancel another day. The
  decision stands, `refund` stays null and a warning is logged. Restore it, and after a sweep the
  refund is made once.

## 7. Owners are paid out

```mermaid
sequenceDiagram
    participant W as Sweep
    participant E as Promoreel
    participant S as Stripe (owner's account)

    W->>E: every 5 minutes, after refunds
    E->>S: accounts.retrieve for accounts not yet ready (refresh_accounts)
    loop each owner that can be paid out
        E->>E: reserve = Σ(amount − fee) of waiting days + Σ released of refunds still owed
        E->>S: balance.retrieve (available JPY)
        alt available − reserve > 0
            E->>S: payouts.create (key promoreel-payout-{org}-{minute}, metadata promoreel_org)
            E->>E: stripe_payouts row
        end
    end
```

**Do:** charged money stays pending in Stripe for days. To test now, save `4000 0000 0000 0077`
as the advertiser's card, send and accept an IO with some days still waiting, then wait for a sweep.

**Check:**
- `select amount, arrival from stripe_payouts;` has a row whose amount is the connected account's
  available balance minus the reserve. Compute the reserve with:

  ```sql
  select coalesce(sum(d.amount - d.fee) filter (where d.status = 'waiting' and i.status = 'accepted'), 0)
       + coalesce(sum(d.amount * d.release_pct / 100) filter (where d.status <> 'waiting'
           and d.refund is null and i.payment_intent is not null), 0)
  from io_days d join io_lines l on l.id = d.line_id join ios i on i.id = l.io_id
  where i.owner_org_id = '<owner org>';
  ```

  This is the query in `settlement.pay_out`.
- The connected account in the Dashboard shows that payout, with metadata `promoreel_org`. The
  amount held back stays on its balance.
- The owner's Earnings lists the payout under "Transfer received".
- Nothing more is paid out on the next sweep until more money becomes available.

## 8. No Stripe key while money is held

**Do:** with a pending, held IO, stop the app, remove `PROMOREEL_STRIPE_SECRET_KEY`, and start it
again.

**Check:**
- Withdrawing or declining that IO shows "Card payments aren't set up on this Promoreel." The IO
  stays `pending`, and its hold is untouched in the Dashboard.
- The sweep logs a warning naming the IO and carries on with everything else.
- No advertiser can add a card, and no owner can set up Stripe.
- Put the key back: the next withdraw or expiry releases the hold.

## Idempotency keys

Every Stripe write carries a key built from Promoreel ids. Find them in Dashboard → Developers →
Logs (filter by idempotency key) when tracing a retry:

| Call | Key |
| --- | --- |
| Advertiser's customer | `promoreel-customer-{org}` |
| Owner's account / manual payouts | `promoreel-account-{org}` / `…-manual` |
| Clone the card / hold | `promoreel-io-{io}-{payment method}-{total}-clone` / `…-hold` |
| Capture / cancel | `promoreel-io-{io}-capture` / `promoreel-io-{io}-cancel` |
| Day refund / fee refund | `promoreel-day-{line}-{day}-refund` / `…-fee` |
| Payout | `promoreel-payout-{org}-{YYYYMMDDHHMM}` |

Stripe keeps a key for 24 hours. Within that time, a retry with the same key returns the first
result and moves no money twice.

## Not covered

Promoreel has no webhook endpoint: it only calls Stripe and never hears from it. Nothing below
reaches Promoreel, so there is nothing here to verify. Each is handled in the Stripe Dashboard:

- **Disputes and chargebacks.** The advertiser's bank reverses a charge. Stripe takes the money from
  the owner's balance, and Promoreel's pages still show the day as settled.
- **A payout that fails after it was made** (a closed bank account, for example). The money goes
  back to the owner's balance and the next sweep pays it out again. Earnings still lists the
  failed payout under "Transfer received".
- **A refund that fails after it was made** (an expired or closed card, for example). Promoreel has
  already stored the refund id, so it counts the refund as done.

## Sign-off

- [ ] Scenario 0: the automated tests pass
- [ ] 1: the account is ready and its payout schedule is Manual
- [ ] 2: the card is saved, and a replayed return is refused
- [ ] 3: the hold works; a declined card and an owner that isn't ready are refused cleanly
- [ ] 3: 3-D Secure card `4000 0025 0000 3155` holds off-session
- [ ] 4: the capture's application fee equals the sum of the day fees, and 0% sends none
- [ ] 5: decline, withdrawal, expiry and a hold cancelled elsewhere all release the hold
- [ ] 6: refunds and fee refunds match the decision, and a refused one is retried once
- [ ] 7: the payout equals available minus the reserve, and is recorded
- [ ] 8: with no key, held money is refused, never dropped
- [ ] The hold window for JPY Visa card-not-present holds is checked against the 144-hour
      maximum reply deadline
