# What Promoreel keeps and removes

When an organisation leaves Promoreel it is `closing` for at least 14 days (it can stay), and the
sweep closes it once nothing is open: no IO waiting for an answer, no booked day not yet decided,
no refund owed. Closing does this (`src/promoreel/closing.py`):

| | On closed | Why |
| --- | --- | --- |
| Members' passkeys, sessions, sign-in links, invites | removed | nobody acts for it |
| Members' names and emails | name blanked, email replaced with `closed-<id>@invalid`; the real email can sign up again | personal data is no longer needed (個人情報保護法) |
| An advertiser's saved card | detached in Stripe, row removed | no more charges |
| Screens, the QR-scan key, slots | screens unpaired, the key no longer works, slots no longer sold | nothing plays or sells |
| Its library | entries removed | |
| Organisation name, ads, IOs, days, charges, refunds, payouts, reports | kept | the other side's history and the law (電子帳簿保存法, 7 years) |
| An owner's Stripe account | payouts set back to Stripe's automatic schedule; otherwise untouched | it is the owner's |

**Stored files.** Promoreel stores each uploaded file once, by its hash, and two organisations
uploading the same file share it. A file is deleted once no organisation uses it
(`src/promoreel/assets.py`):

- deleting a file or an ad that nothing else uses deletes it straight away;
- a file an IO used is deleted 90 days after that IO's settlement closes, by a daily sweep.

**Not built yet:** deleting kept records once their 7 years have passed; deleting a closed
organisation's files, files uploaded and never used, files an edit dropped from an ad, and a
replaced venue photo or logo.

Each operator running Promoreel says this in its own privacy policy.
