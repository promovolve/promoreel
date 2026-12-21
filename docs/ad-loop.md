# When ads play on a screen

A screen plays a loop of places, up to 30 seconds each. The owner sets two things for each kind of hour:

- **Advertisers:** how many can buy it. Each gets one place in the loop.
- **Yours after every 1, 2, 3 or 4 ads:** the owner's own places, kept even when every ad is sold.

With 8 advertisers and the owner's after every 4 ads, the loop has 10 places:

![One loop of 10 places with 1, 2, 4 and all 8 ads sold: the ads evenly spaced, the owner's playlist in all the places left](images/ad-loop.svg)

- **Order:** the booked ads are evenly spaced. The owner's playlist fills all the places left, so places
  nobody bought are the owner's too.
- **How often an ad plays:** once a loop, so at least 3600 ÷ (30 × places) times an hour: here, 12.
- **How many places:** advertisers + (advertisers ÷ the owner's setting, rounded up), at most 20. That
  allows 10, 13, 15 or 16 advertisers with the owner's after every 1, 2, 3 or 4 ads.
- **The playlist** plays in order and goes on in the next loop where it stopped. A short one repeats. It
  holds at most 60 items, so all of them get their turn even sold out.
- **Several creatives in one booking** take turns, one each loop, in the same place.
- **Nothing booked:** the playlist alone. **Nothing in the playlist:** the booked ads alone, back to back.
- **When something changes** (a booking, the playlist, the news), the screen carries on from where it
  was. An ad finishes first; weather or news is cut short.
- **While days are sold,** the owner can't lower the number of advertisers or make the loop longer: that
  would break what buyers were promised.

The owner sees the loop drawn when setting up a slot, and on the Programme tab with what is sold and in
the playlist.

A web page has no such loop: each view shows one booked ad, picked at random, or the playlist when
nothing is booked.

In the code: `src/promoreel/loop.py` has the loop's length and order (`loop_length`, `build_loop`), and
`Sequence` (`design/src/widgets/sequence.ts`) plays it.
