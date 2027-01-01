# Using an iPad as a screen

An iPad runs a screen in Safari at `/screen`. It needs iPadOS 16 or later; an older one shows a message
that the device is too old.

## Before you leave it running

Menu names can differ a little between versions.

| Setting | Where | Why |
|---|---|---|
| **Auto-Play Video Previews: on** | Settings → Accessibility → Motion (設定 → アクセシビリティ → 動作) | When it is off, newer versions of Safari start no video without a tap |
| **Low Power Mode: off** | Settings → Battery (設定 → バッテリー → 低電力モード) | It also stops videos from starting. Keep the iPad plugged in |
| **Auto-Lock: Never** | Settings → Display & Brightness (設定 → 画面表示と明るさ → 自動ロック → なし) | Otherwise the iPad goes to sleep |
| **Guided Access** (optional) | Settings → Accessibility (設定 → アクセシビリティ → アクセスガイド) | Keeps people from leaving the page |

Reload the page after you change one of the first two.

## Videos show their first picture and never move

Each video shows a still picture for about 18 seconds, then the next one does the same, while the weather
and news play as usual. Safari is refusing to start the videos; the files and the network are fine.

1. Check the first two settings above, and reload the page.
2. Open the page in Safari itself, not inside another app such as a chat app or a QR code reader.
3. Restart the iPad.

An update can bring this on with no setting changed: since May 2026
[WebKit, Safari's engine, obeys Auto-Play Video Previews](https://bugs.webkit.org/show_bug.cgi?id=315426),
which it ignored before. We saw an iPad on iPadOS 27.2.1 freeze on files that another on 26.4.2 played.
Whether this setting was the cause there is not confirmed yet.

To see it in the database, look at the screen's rows in `plays`: `error = 'playback'`, `position = 0` and
`viewable = false` on every video. A widget's rows also have `viewable = false`, but no error.

## Why not an app of our own

An app that shows `/screen` in a web view would not avoid this: WebKit applies both settings to web views
too. Only playing the videos with the iPad's native player would, and that means rebuilding the player and
keeping text, QR codes and widgets in step with it.

An app would keep the iPad awake and, with device management, could start by itself and be updated from
afar. That may be worth it for many iPads in shops. For a few, Safari with Guided Access does most of it.
