# Editor checklist

What an advertiser does in the ad editor, start to finish. Run it in the browser after any change to the editor
(Promoreel's `design/` or Cuelay's `src/editor/`). Each step says what you should see; anything else is a bug.
It replaces the critique rounds for the editor: every real bug those found was on this path.

Setup: `cd design && npm run build`, then `DEMO_DB=promoreel_money_look dev/demo.sh` and sign in as Demo Foods.
To try edits without touching that draft, use Cuelay's own editor (`HTTP=1 npm run dev -- --port 5199` in
`~/cuelay`, http://localhost:5199/editor/); steps 8–12 need Promoreel.

1. Open an ad from 広告 → 編集. The zoom pill reads 「店内スクリーン · …%」. The bar says 自動保存済み (no time)
   and which version bookings play.
2. Pick the video (動画). It fills the canvas; the timeline shows its length.
3. レイヤー → QRコード. It lands bottom-right with 「QRコード: リンク先を設定してください」 on it.
4. レイヤー → 質問. The view switches to Webページ, the playhead jumps to the question, and the card is drawn.
5. 動画の動き → L字画面. The video shrinks and the L fills the rest. **The QR code stays on top of the L.**
   In the layer list the L字画面 row is last. Drag another layer below it: it stops just above.
6. Open a menu (表示) and press ↓ and Delete. The menu moves; the selected layer does not move or vanish.
7. 表示 → 店内スクリーン, then プレビュー. No sound plays. 編集に戻る stops it.
8. Edit something, wait two seconds. The bar shows 保存中…, then 自動保存済み. Reload: the edit is still there.
9. Press the toolbar's version button. The dialog's heading and its filled button say the same words as the
   button you pressed (予約できる状態にする, or 新しいバージョンを作る once a version exists). Enter goes
   back (focus is on 編集に戻る); a missing link on the QR code is listed first.
10. Make it. The dialog says 予約できるようになりました and offers このバージョンで予約する.
11. Back in the editor, change anything. The button now reads 新しいバージョンを作る and the bar says bookings
    play the older version.
12. Switch to English (English, at the foot of 広告's menu), reopen the editor and glance over steps 1, 5 and 9: nothing wraps or is cut off.
