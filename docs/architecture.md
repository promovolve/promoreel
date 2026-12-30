# How it all connects

Promoreel is one Python program. On Kubernetes, two or more pods run it as one
[ohra](https://github.com/hanishi/ohra) cluster, with Postgres behind them:

![Browsers and screens reach any pod through the Kubernetes Service. Every pod runs the web routes and its own actors; the listener, the sweep and the sharded entities run once in the whole cluster. Postgres, R2, Stripe and the weather and news sources are outside it.](images/architecture.svg)

**Postgres is the truth.** The actors hold only what can be lost with a pod: open streams, pairing
codes, sign-ins in progress, counters, copies, and the last moment's web views and answers.

## On every pod

| Actor | What it does |
| --- | --- |
| `screen-holder` | Holds the event streams (`/screen/events`) of the screens connected to this pod. Sends at most one update a second for each slot. |
| `open-searches` | Holds the event streams (`/venues/events`) of the venue searches open on this pod. Sends at most one update a second. |
| `slots-topic` | This pod's end of the ohra `Topic` for screens: "this slot may have changed", or a scan. |
| `venues-topic` | The same for searches: "the venues may have changed". |
| `delivery-writer` | Writes plays, views and answers to Postgres in batches. |
| `site-map` | Which websites may show each web slot, in memory: read from Postgres at the start and after each change, and copied between pods with ohra's Distributed Data. |

## Once in the whole cluster

ohra picks the pod. If that pod goes away, a singleton starts again on another one, and an entity
starts again, empty, when it is next needed.

| Actor | Kind | What it does |
| --- | --- | --- |
| `listener` | singleton | Listens to Postgres and passes on what it hears. |
| `sweep` | singleton | Expires orders, settles days, refunds, pays out and cleans up. A Postgres lock keeps two from running at once. |
| `ScreenPairing` | one per code | Keeps a pairing code for 15 minutes, and tells the waiting screen when someone claims it. |
| `PasskeyChallenge` | one per sign-in | Keeps a passkey challenge, usable once, so a sign-in may start on one pod and finish on another. |
| `ClientAddress` | one per address | Counts attempts, so the limits hold across pods. |
| `OutsideSource` | one per source | Fetches a weather forecast or a news feed once for every screen that shows it. |

## When something changes

Postgres sends a `NOTIFY` only if the transaction commits, so nobody hears of a change that didn't
happen. The message only says that something changed: the screen or page fetches again.

```mermaid
sequenceDiagram
    participant Any as Any pod
    participant DB as Postgres
    participant L as listener
    participant Topics as slots-topic, venues-topic
    participant Pods as Pods with open streams
    participant Out as Screens and searches

    Any->>DB: a booking commits
    DB-->>L: NOTIFY promoreel_slot, promoreel_venues
    par to the slot's screens
        L->>Topics: publish SlotChanged
        Topics->>Pods: to screen-holder on every pod
        Pods-->>Out: event: changed
        Out->>Any: fetch the schedule
    and to open searches
        L->>Topics: publish VenuesChanged
        Topics->>Pods: to open-searches on every pod
        Pods-->>Out: event: changed
        Out->>Any: fetch the list
    end
```

- **A member's QR scan** goes through `slots-topic` too (`promoreel_scan`), and only the scanned screen is told.
- **When the listener reconnects,** it may have missed something, so it tells every screen and open
  search to fetch again.
- **A topic doesn't repeat a lost message,** so a screen also asks for its schedule every 5 minutes. If
  nothing changed, what is playing carries on.

## Starting, and new versions

- **Joining:** pods find each other through the Kubernetes API, then talk over mutual TLS with the
  certificate `dev/cluster-tls.sh` makes. A new cluster forms once two pods have found each other.
- **Ports:** 8140 for the web (the example's Service publishes it on 8150), 2551 between pods, 7626 for health checks and for finding each other.
- **A new ohra version** may not talk to the old one. If so, scale to 0 before starting the new pods;
  0.9 needed this.
- **One process:** without `PROMOREEL_CLUSTER`, everything above runs in a single process, with no
  cluster.

The code: [`runtime.py`](../src/promoreel/runtime.py) starts the actors, and
[`push.py`](../src/promoreel/push.py) has the listener, the screen holder and the searches. The
manifest is [`deploy/k8s`](../deploy/k8s).
