# Promoreel as three pods: the trial

Promoreel run as an ohra cluster on Docker Desktop's Kubernetes (context `docker-desktop`): three
pods of `promoreel:dev` and one Postgres, from `deploy/k8s/promoreel.yaml`. The goals are the spec's
(`docs/superpowers/specs/2026-12-01-ohra-cluster-design.md`). Run on 2026-12-01.

The trial is published on **http://localhost:8150**, not 8140: the owner's own demo runs on
localhost:8140 and :8142. The pods still listen on 8140 inside; the Service maps 8150 to it, and
`PROMOREEL_ORIGIN=http://localhost:8150` is set in the manifest.

## Running it

```sh
# once: the design bundle, built on the host (its Vite build imports ../../cuelay)
dev/k8s.sh image     # docker build, then load the image onto the node (kind doesn't see local images)
ENV_FILE=/path/to/.env dev/k8s.sh secret   # Secret promoreel-r2 from exactly five PROMOREEL_R2_* keys, or it stops
ENV_FILE=/path/to/.env dev/k8s.sh stripe   # optional: Secret promoreel-stripe, a sk_test_/rk_test_ key only; without it, no cards
dev/k8s.sh up        # kubectl apply
dev/k8s.sh restart   # a new image, rolled out pod by pod
dev/k8s.sh down      # everything but the Postgres volume claim (data-postgres-0)
dev/k8s.sh phone     # QR links name this Mac's Wi-Fi address (PROMOREEL_SCAN_ORIGIN), so a phone scans
OWNER_KEY=… dev/k8s.sh owner   # the owner's member site on :8142 (dev/owner.py)
```

The image logs INFO from every logger (`deploy/k8s/logging.ini`, passed with `--log-config`):
uvicorn's default config shows only uvicorn's lines, and ohra's joining, leaving and downing are
INFO. Pod logs are in UTC; the client timestamps below are the laptop's (UTC+9).

### Helpers used

All with `kc() { kubectl --context docker-desktop "$@"; }`.

- Management, from inside a pod:
  `kc exec POD -c promoreel -- python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:7626/cluster/members').read().decode())"`
  (also `/cluster/shards/Slot`, `/cluster/shards/PasskeyChallenge`).
- One port-forward per pod, to pin a stream or a request to it:
  `kc port-forward pod/POD 18150:8140` (18151, 18152 for the others).
- Seed (the cluster's Postgres starts empty): `kc exec -i POD -c promoreel -- python - < seed.py`,
  where seed.py, through the app's own functions, makes an owner (`create_integration`), two
  screen slots A and B of it (`create_slot(..., placement="screen")`), a creative with a QR layer
  (`creatives.store`, no files, so nothing goes to R2), books it on A today with an offer
  (`book(..., Offer("10% off", "TRIAL10"))`) and issues pairing codes (two for A, one for B).
- Book through a given pod: `kc exec -i POD -c promoreel -- python - SLOT SHA < book.py`, which runs
  `book(conn, slot, sha, today, today)` there (`book` NOTIFYs the slot in its transaction).
- A screen: a small httpx client that `POST /screen/pair`s with a code, then holds
  `GET /screen/events` and prints each event with the time; after a drop it reconnects to the
  next base URL it was given (the pod's port-forward first, then http://localhost:8150).
- A scan: `GET /screen/state` with the screen's token, the QR layer's `/q/{code}`, the
  `?scan=` id from the redirect, then `POST /owner/v1/scans/{id}/member` with the owner key.
- Membership watch: `/cluster/members` polled every ~1 s through `kc exec`, printed on change.

## Results

### Bring-up: pass

`dev/k8s.sh image`, `dev/k8s.sh secret`, `dev/k8s.sh up`;
`kc wait --for=condition=Ready pod -l app=promoreel` — all three Ready 41 s after apply.

Secret `promoreel-r2`: a first attempt, before the script checked what it read, created it
empty. The owner creates it with the fixed `dev/k8s.sh secret` (exactly five `PROMOREEL_R2_*`
keys or it stops; an `export ` and one pair of quotes dropped), then the pods are restarted. R2 is
not exercised in the trial so far: with no R2 setting the pods store media on their own disk,
and this trial's creative has no files.

### Goal 1, one cluster through Kubernetes discovery: pass

`/cluster/members` from a pod:

```
"members": [ {"node": "ohra://promoreel@10.244.0.7:2551", "status": "Up"},
             {"node": "ohra://promoreel@10.244.0.8:2551", "status": "Up"},
             {"node": "ohra://promoreel@10.244.0.9:2551", "status": "Up"} ],
"unreachable": [], "leader": "ohra://promoreel@10.244.0.7:2551"
```

A pod that starts later finds the others the same way (logs of a rollout's new pod):

```
INFO ohra.management.kubernetes: Querying for pods with label selector: [app=promoreel]. Namespace: [default]. Port: [management]
INFO ohra.management.bootstrap: Contact point [ohra://promoreel@10.244.0.16:2551] returned [4] seed-nodes [...]
INFO ohra.management.bootstrap: Joining [ohra://promoreel@10.244.0.19:2551] to existing cluster [...]
```

### Goal 2, a booking through pod B reaches a stream on pod A once: pass

Pods: P0 `…5h5lk` (10.244.0.7), P1 `…6kwrq` (10.244.0.9), P2 `…8qmzl` (10.244.0.8). Screen s1
paired and streaming through P0's port-forward, s2 through P1's, both on slot A. Slot A's entity
was on P0 (`/cluster/shards/Slot`: P0 `{"shardId": "866", "numEntities": 1}`, P1 and P2 none).
Booked on A through P2 at 23:32:04:

```
23:31:52 s1 open http://localhost:18150 200
23:31:52 s1 event changed {}      # the route's first changed
23:31:52 s1 event changed {}      # the holder's SlotNew on its first watch (ruling R3, harmless)
23:32:04 s1 event changed {}      # the booking: once
23:31:52 s2 open http://localhost:18151 200
23:31:52 s2 event changed {}
23:31:52 s2 event changed {}
23:32:04 s2 event changed {}      # the booking: once, on a pod that holds neither entity nor listener
```

### Goal 3, a scan reaches only the scanned screen: pass

s1's QR scanned and claimed through P2 at 23:32:24, then s2's through P0 at 23:32:34 (both 200,
booking `b43e9ca9…`):

```
23:32:24 s1 event scanned {"booking": "b43e9ca9-…", "age": 0.0}
23:32:34 s2 event scanned {"booking": "b43e9ca9-…", "age": 0.0}
```

s2 heard nothing at 23:32:24, s1 nothing at 23:32:34.

### Goal 4, a pod deleted: pass (graceful and forced)

**Graceful** `kc delete pod …5h5lk` at 23:34:01: P0 held slot A's entity, the singletons (it was
the oldest; the `listen` connection's `client_addr` in `pg_stat_activity` was 10.244.0.7) and
s1's stream. Membership (watch through P1):

```
23:34:06 10.244.0.7=Leaving ... oldest=10.244.0.8:2551
23:34:08 10.244.0.12=Up 10.244.0.7=Exiting ...
23:34:10 10.244.0.12=Up 10.244.0.8=Up 10.244.0.9=Up unreachable=[]
```

s1 dropped at 23:34:07 and reconnected through localhost:8150 at 23:34:08. Slot A's entity moved
to …8qmzl (shard 866), the `listen` connection to 10.244.0.8. A booking through another pod at
23:34:18 reached both (`23:34:19 s1 event changed`, `23:34:19 s2 event changed`), and a scan of
s1 through the Service at 23:34:30 reached s1 alone (`23:34:30 s1 event scanned`).

**Forced** `kc delete pod …8qmzl --grace-period=0 --force` at 23:34:43, the pod then holding the
entity and the listener:

```
23:34:49 ... 10.244.0.8=Up ... unreachable=['ohra://promoreel@10.244.0.8:2551']
23:34:55 10.244.0.12=Up 10.244.0.13=Up 10.244.0.9=Up unreachable=[] oldest=10.244.0.9:2551
```

The split-brain resolver downed it (stable-after 5 s) and it was removed 12 s after the kill.
s1 reconnected at 23:34:47; both screens got the relocated entity's SlotNew at 23:35:00–01. Slot
A's entity was then on …6kwrq, the `listen` connection from 10.244.0.9. A booking at 23:35:24
reached both (`23:35:25 changed` on s1 and s2), a scan of s2 at 23:35:28 reached s2 alone.

The sweep singleton isn't observed directly (it runs every 300 s and holds its lock only for a
transaction); it is started by the same ClusterSingleton machinery as the listener, which moved.

### Goal 5, a rolling deploy leaves without downing: pass

`dev/k8s.sh restart` at 14:39:39 UTC (23:39:39 local), with every pod logging INFO, a booking on
A every ~8 s through whichever pod was running, and s1, s2 (slot A) and sB (slot B) streaming.
Every old pod's log and every new pod's log (`kc logs`, `kc logs -f` on the old ones until they
ended) has no `SBR is downing`, no `marked as DOWN`, no `Marking node as UNREACHABLE`. Each old
pod:

```
14:39:54,455 INFO uvicorn.error: Shutting down
14:39:54,560 INFO ...10.244.0.19:2551.system.cluster: Marked address [... 10.244.0.19 ...] as [leaving]
14:39:57,098 INFO ...10.244.0.19:2551.system.cluster: Exiting completed
14:39:57,100 INFO ...10.244.0.17:2551.system.cluster: Exiting confirmed [... 10.244.0.19 ...]
14:39:57,984 INFO ...10.244.0.17:2551.system.cluster: Leader is removing confirmed Exiting node [... 10.244.0.19 ...]
```

(…18 the same at 14:40:06–16, …17 at 14:40:18–27, handing its Slot and ClientAddress shards
off first.) Membership went Up → Leaving → Exiting → removed for each, `unreachable=[]` throughout.
Every booking reached both slot-A screens, including across the reconnects:

```
23:40:08 book → 23:40:08 s1 changed, s2 changed
23:40:16 book → 23:40:16 s1 changed, s2 changed
23:40:23 s1, s2, sB drop; 23:40:24–25 reopen through localhost:8150
23:40:25 book → absorbed in the reopen's changed events
23:40:33, :42, :50 books → 23:40:34, :42, :51 s1 changed, s2 changed
```

Two notes:
- An earlier rollout, before the INFO logging, showed two Exiting members briefly in
  `unreachable` (23:37:30) just before their removal at 23:37:31; still no Down status was ever
  seen, and the logged rollout above had none.
- uvicorn's `--timeout-graceful-shutdown 5` ends open streams by cancelling them, which logs
  `ERROR uvicorn.error: Cancel N running task(s), timeout graceful shutdown exceeded` and a
  CancelledError traceback per stream. Expected (a stream never finishes on its own) and harmless:
  the screens reconnect; noise in the logs.

### Goal 6, idle entities passivate, a later subscriber still hears: pass

Slot B had no screen. A booking on B at 23:35:40 started its entity (shard 430 on …b7wt7,
`/cluster/shards/Slot` polled every ~4 s); it was there through 23:36:07 and gone at 23:36:12
(~30 s idle), while slot A's (watched) stayed. Then screen sB paired and subscribed through
localhost:8150 at 23:36:28 (B's entity started again on the watch), and a booking on B through
another pod at 23:36:31 reached it: `23:36:31 sB event changed {}`.

### Goal 7, passkey sign-in begun on one pod finishes on another: pending owner

Needs a browser and a passkey. The operator was made in a pod:

```sh
kc exec POD -c promoreel -- python -m promoreel operator op@trial.test   # prints http://localhost:8150/link/…
```

To check: open the link, set up the passkey, sign out, sign in at http://localhost:8150/login.
Then

```sh
for p in $(kc get pods -l app=promoreel -o name); do echo "== $p"; kc logs $p -c promoreel | grep 'passkey/login'; done
```

shows which pod answered `POST /passkey/login/begin` and which `POST /passkey/login/finish`
(both 200). A browser keeps one connection open, so the two often land on the same pod; the
challenge itself lives in a PasskeyChallenge entity, wherever its shard is, so a different pod
is not needed for the point, but sign in again in a new private window until the two differ.

Done without a browser: begin through P0's port-forward, finish through P1's with an unknown
credential (`Origin: http://localhost:8150`):

```
begin via pod 0: 200
finish 1 via pod 1: 401 {"error":"このパスキーは登録されていません。"}   # "not recognized": pod 1 took pod 0's challenge
finish 2 via pod 1: 400 {"error":"問題が発生しました。もう一度お試しください。"}   # the challenge is used up
…25vfx: "POST /passkey/login/begin HTTP/1.1" 200
…bkbq2: "POST /passkey/login/finish HTTP/1.1" 401
…bkbq2: "POST /passkey/login/finish HTTP/1.1" 400
```

### Goal 8, single process keeps working: pass

Per ruling R5, checked by the full pytest suite (single-process mode: no `PROMOREEL_CLUSTER`) and
the per-task gate, not by `dev/check.sh` nor `dev/demo.sh` (it binds 8140, where the owner's demo
runs). `dev/check.sh` runs ruff format, ruff check and pyright, which were already red on main
86eec37 before this branch (measured then, in the branch's task ledger): pyright 167 errors,
`ruff check` 4 E501 (i18n.py:147, routes_ads.py:31, test_report_routes.py:262–263),
`ruff format --check` 15 files to rewrite. The same commands on this branch now:

```
$ git diff --name-only f49b877..HEAD -- '*.py'     # this task's Python files: none
$ uv run ruff check --output-format concise
src/promoreel/i18n.py:147:100: E501 Line too long (100 > 99)
src/promoreel/routes_ads.py:31:100: E501 Line too long (100 > 99)
tests/test_report_routes.py:262:100: E501 Line too long (102 > 99)
tests/test_report_routes.py:263:100: E501 Line too long (109 > 99)
Found 4 errors.
$ uv run ruff format --check
15 files would be reformatted, 164 files already formatted
$ .venv/bin/pyright
167 errors, 0 warnings, 0 informations
$ PROMOREEL_TEST_DATABASE_URL=... .venv/bin/pytest -q
867 passed in 212.91s (0:03:32)
```

All four equal main's baseline: nothing new from this branch.

### Client addresses through the Service: one address on Docker Desktop

Six `GET /login` through localhost:8150 with the default `externalTrafficPolicy: Cluster`: every
one logged from `10.244.0.1` (the node, after kube-proxy's SNAT). With
`externalTrafficPolicy: Local` (now in the manifest): every one from `172.18.0.8`, Docker
Desktop's load-balancer proxy on the kind network. So on Docker Desktop every client still shows
as one address, since all traffic comes from the laptop through that proxy; whether `Local`
keeps real client addresses needs a cloud load balancer (or uvicorn's `--proxy-headers` behind
a proxy that sets them). The per-address limits (pairing attempts, sign-ins) therefore count the
whole laptop as one client in this trial.
