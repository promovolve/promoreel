"""Japanese for the pages: user-facing strings are English in code, `t()` looks them up."""

from typing import Literal

JA: dict[str, str] = {
    "Sign in": "サインイン",
    "Sign in with your passkey": "パスキーでサインイン",
    "Sign out": "サインアウト",
    "No account yet?": "アカウントをお持ちでない方は",
    "Sign up": "新規登録",
    "Thanks. You can sign in once the operator approves your organisation.": (
        "お申し込みありがとうございます。運営者が組織を承認すると、サインインできるようになります。"
    ),
    "Today": "今日",
    "Needs you": "対応が必要",
    "Declined or expired in the last 7 days": "過去7日に却下・期限切れ",
    "Ads the owner stopped in the last 7 days": "過去7日にオーナーが止めた広告",
    "Organisations waiting for approval": "承認待ちの組織",
    "Slots waiting for approval": "承認待ちの配信面",
    "Make a creative": "広告を作る",
    "As {side}": "{side}として",
    "Not found": "見つかりません",
    "There is nothing here.": "ここには何もありません。",
    "Advertiser": "広告主",
    "Operator": "運営者",
    "Advertiser and owner": "広告主とオーナー",
    "Owner": "オーナー",
    "Role": "権限",
    "Admin": "管理者",
    "Member": "メンバー",
    "Make admin": "管理者にする",
    "Make member": "メンバーに戻す",
    "Make operator": "運営者にする",
    "Revoke operator": "運営者から外す",
    "Make this person an operator? They can see every organisation and manage the market.": (
        "この人を運営者にしますか？すべての組織を閲覧し、市場を管理できるようになります。"
    ),
    "No access": "アクセスできません",
    "Your account can't open this page.": "お使いのアカウントではこのページを開けません。",
    "Passkeys are not supported by this browser.": "このブラウザはパスキーに対応していません。",
    "Something went wrong. Please try again.": "問題が発生しました。もう一度お試しください。",
    "Open this site at {origin} and try again.": (
        "{origin} でこのサイトを開いて、もう一度お試しください。"
    ),
    "That passkey is not recognized.": "このパスキーは登録されていません。",
    "Your passkey didn't check it's you (PIN, fingerprint or face). Use one that does.": "パスキーで本人確認（PIN・指紋・顔）ができませんでした。本人確認できるパスキーを使ってください。",  # noqa: E501
    "Too many sign-ins in progress. Try again in a few minutes.": (
        "サインインが混み合っています。数分後にもう一度お試しください。"
    ),
    # signup, link
    "Email": "メールアドレス",
    "Your name": "お名前",
    "Organisation name": "組織名",
    "Sign up with a passkey": "パスキーで登録",
    "Set up your passkey": "パスキーを設定",
    "Create a passkey": "パスキーを作成",
    "Link not valid": "リンクが無効です",
    "One of the fields is too long.": "長すぎる項目があります。",
    # routes_org
    "Members": "メンバー一覧",
    "Organisation": "組織",
    "Back to the operator": "運営者に戻る",
    "Name": "名前",
    "Remove this member? Their account is deleted.": (
        "このメンバーを削除しますか？アカウントも削除されます。"
    ),
    # routes_op
    "Organisations": "組織一覧",
    "Status": "状態",
    "Created": "作成日",
    "Approved": "承認済み",
    "Approve": "承認する",
    "Reject": "却下する",
    "Reject {name}": "{name}を却下",
    "Taken from what each booked day pays the owner. A sent IO keeps the fee it was sent with.": "予約された各日の売上から差し引きます。送信済みの広告掲載申込は、送信時の手数料のままです。",  # noqa: E501
    "How long an owner has to answer an IO, from when it is sent. A sent IO keeps its deadline.": "オーナーが広告掲載申込に回答できる時間です（送信時から数えます）。送信済みの広告掲載申込の期限は変わりません。",  # noqa: E501
    "It can't sign in; the reason shows when its admin tries.": (
        "この組織はサインインできなくなります。管理者がサインインしようとすると、この理由が表示されます。"
    ),
    "It keeps the sides it has; its admins see the reason on Members.": (
        "今の区分のままです。管理者にはメンバー画面でこの理由が表示されます。"
    ),
    "Advertisers can't book it; the owner sees the reason on Slots.": "広告主はこの配信面を予約できません。オーナーには配信面の画面でこの理由が表示されます。",  # noqa: E501
    "Rejected (reason: {reason})": "却下（理由: {reason}）",
    "Suspended (reason: {reason})": "利用停止中（理由: {reason}）",
    "Leaving": "退会手続き中",
    "Closed": "退会済み",
    "Suspended": "利用停止中",
    "Reason: {reason}. You can see your records; nothing can be changed.": (
        "理由：{reason}。記録は見られますが、変更はできません。"
    ),
    "Closes on or after {day}, once nothing is open.": (
        "{day} 以降、未完了のものがなくなると退会が完了します。"
    ),
    "Stay": "退会を取り消す",
    "Not taking bookings now": "現在、広告掲載申込を受け付けていません",
    "Apply again": "もう一度申請する",
    "This organisation can't take a side now.": "この組織は今は区分を追加できません。",
    "Leave": "退会する",
    "New bookings stop now, and IOs waiting for an answer close.": (
        "新しい広告掲載はすぐに止まり、返事待ちの広告掲載申込は閉じます。"
    ),
    "Booked days run to their end. Your pages stay open to read.": (
        "予約済みの日は最後まで続きます。ページは閲覧できます。"
    ),
    (
        "After at least 14 days, once nothing is open, it closes: sign-ins, names and emails,"
        " the saved card, screens and the QR-scan key are removed."
    ): (
        "14 日以上たち、未完了のものがなくなると退会が完了します。サインイン、氏名とメール、"
        "登録カード、スクリーン、QR スキャンのキーは削除されます。"
    ),
    "IOs, charges, payouts and reports are kept for 7 years.": (
        "広告掲載申込、請求、入金、レポートは 7 年間保存されます。"
    ),
    "You can stay until it closes.": "完了までは退会を取り消せます。",
    "Former member": "元メンバー",
    "Your organisation is suspended: nothing can be changed.": (
        "組織は利用停止中のため、変更はできません。"
    ),
    "Your organisation is leaving: nothing can be changed.": (
        "組織は退会手続き中のため、変更はできません。"
    ),
    "Suspend": "利用停止",
    "Reinstate": "利用再開",
    "This organisation can't be suspended now.": "この組織は今は利用停止にできません。",
    "This organisation isn't suspended.": "この組織は利用停止中ではありません。",
    "The applicant will see this reason.": "この理由は申請者に表示されます。",
    "Signed up": "登録日",
    "Decide": "判断",
    "No organisations are waiting.": "承認待ちの組織はありません。",
    "No requests are waiting.": "承認待ちの申請はありません。",
    "Approved and rejected": "承認済み・却下",
    "Approved {name}.": "{name} を承認しました。",
    "Rejected {name} (reason: {reason}).": "{name} を却下しました（理由: {reason}）。",
    "Suspended {name} (reason: {reason}).": "{name} の利用を停止しました（理由: {reason}）。",
    "Reinstated {name}.": "{name} の利用を再開しました。",
    "Approved {name} as an advertiser.": "{name} を広告主として承認しました。",
    "Approved {name} as an owner.": "{name} をオーナーとして承認しました。",
    "Rejected {name}'s request (reason: {reason}).": (
        "{name} の申請を却下しました（理由: {reason}）。"
    ),
    "Reason": "理由",
    "Invite a member": "メンバーを招待",
    "Invite link": "招待リンク",
    "Works once, for 24 hours.": "1回のみ、24時間有効です。",
    "Passkeys": "パスキー",
    "Device": "端末",
    "Added": "追加日",
    "Last used": "最終使用日",
    "You can't remove your only passkey.": "パスキーが1つだけのときは削除できません。",
    "Remove this passkey? Your other devices are signed out.": (
        "このパスキーを削除しますか？ほかの端末はサインアウトされます。"
    ),
    "Scan with your phone, or open this link on the other device:": (
        "スマートフォンで読み取るか、追加する端末でこのリンクを開いてください："
    ),
    "Passkey link": "パスキーのリンク",
    "Add a passkey on another device": "別の端末にパスキーを追加",
    "Remove": "削除",
    "Join {org}": "{org} に参加",
    "Join with a passkey": "パスキーで参加",
    # accounts.refusal
    "This account has no organisation.": "このアカウントはどの組織にも属していません。",
    "Your organisation is waiting for approval.": "組織は承認待ちです。",
    "Your organisation was not approved.": "組織は承認されませんでした。",
    # playlist.PlaylistError
    "No such slot.": "その配信面はありません。",
    "No such item.": "その項目はありません。",
    "Press Put on screens in the video's editor first.": "先に編集画面で「スクリーンに出す」を押してください。",  # noqa: E501
    "An ad is at most 30 seconds.": "広告は30秒までです。",
    "Choose one of your videos.": "ご自身の広告を選んでください。",
    # market.MoneyError
    "The fee is 0 to 100 %.": "手数料は0〜100%で指定してください。",
    "The deadline is at least 1 hour.": "期限は1時間以上にしてください。",
    "The deadline is at most 144 hours (6 days).": "期限は最長144時間（6日）です。",
    "This line is already cancelled from that day.": "この明細はその日からキャンセル済みです。",
    # accounts.AccountError
    "Enter an email address.": "メールアドレスを入力してください。",
    "That email already has an account.": "このメールアドレスはすでに登録されています。",
    "Fill in every required field.": "必須項目をすべて入力してください。",
    "Already decided.": "すでに審査済みです。",
    "Only an approved organisation can ask.": "承認済みの組織のみ申請できます。",
    "Your organisation already has that side.": "この組織はすでにその区分を利用しています。",
    "A request is already waiting for review.": "すでに承認待ちの申請があります。",
    "Your request is waiting for review.": "申請は承認待ちです。",
    "Your request was not approved:": "申請は承認されませんでした：",
    "An organisation needs at least one admin.": "組織には管理者が1人以上必要です。",
    "There must be at least one operator.": "運営者が1人以上必要です。",
    "That person is no longer a member.": "その方はすでにメンバーではありません。",
    "An operator's role can't be changed here.": "運営者の権限はここでは変更できません。",
    "An operator can't be removed here.": "運営者はここでは削除できません。",
    "Message (optional)": "メッセージ（任意）",
    "Ask to also be an owner": "オーナーとしての利用を申請",
    "Ask to also be an advertiser": "広告主としての利用を申請",
    "Request sent. The operator will review it.": "申請しました。運営者が審査します。",
    "Requests to add a side": "区分追加の申請",
    "Side": "区分",
    "Main": "メイン",
    "Getting started": "はじめに",
    "Done": "済み",
    "Nothing needs you today.": "今日の対応はありません。",
    "Nothing needs you as {side}.": "{side}としての対応はありません。",
    "Bookable": "予約できる",
    "Changed since this version": "このバージョン以降に変更あり",
    "Bookings play the {when} version. Your edits reach them once you press “Make a new version” in"
    " the editor.": (
        "予約では {when} のバージョンが流れます。編集した内容は、編集画面で"
        "「新しいバージョンを作る」を押すと予約できます。"
    ),
    "Videos": "広告",
    "New video": "新しい広告",
    "You have no videos yet. Make one with “New video”.": "広告はまだありません。「新しい広告」から作ります。",  # noqa: E501
    "Delete": "削除",
    "Delete it? It can't be undone.": "削除しますか？元に戻せません。",
    "In progress": "作成中",
    "This creative can't be deleted": "この広告は削除できません",
    "This video can't be deleted": "この広告は削除できません",
    "No such ad.": "見つかりません。",
    "Edit {name}": "「{name}」を編集",
    "Delete {name}?": "「{name}」を削除しますか？",
    "Remove {name} from this slot? Nothing plays on it here until you pair it again.": "「{name}」をこの配信面から外しますか？もう一度ペアリングするまで、ここでは流れません。",
    "Remove {network} from the allowed addresses?": "「{network}」を許可するアドレスから削除しますか？",
    "The integration is already off.": "連携はすでにオフです。",
    "A coupon or survey on your slots is waiting for an answer. Answer it first.": (
        "配信面のクーポンまたはアンケートが承認待ちです。先に回答してください。"
    ),
    "Your slots have bookings running. Turn it off when they end.": (
        "配信面で掲載中の予約があります。終わってからオフにしてください。"
    ),
    "Turn off": "連携をオフにする",
    "Turn the integration off? Scans stop reaching your app, the key stops working and your"
    " coupon fields are removed.": (
        "連携をオフにしますか？スキャンはアプリに届かなくなり、キーは使えなくなります。"
        "クーポンの項目も削除されます。"
    ),
    "Card not removed": "カードを削除できませんでした",
    "Something is held on this card or still to be charged.": (
        "このカードで確保中、またはこれから請求される金額があります。"
    ),
    "Remove the card": "カードを削除",
    "Remove the card? You can add one again any time.": (
        "カードを削除しますか？いつでも追加し直せます。"
    ),
    "Delete this application": "申込書を削除",
    "Delete this application and all its lines? It can't be undone.": (
        "申込書とすべての明細を削除しますか？元に戻せません。"
    ),
    "Something is sold or waiting for an answer here.": (
        "掲載中・掲載予定の予約、または承認待ちの広告掲載申込があります。"
    ),
    "This slot has ended.": "この配信面は終了しています。",
    "End this slot": "この配信面を終了する",
    "End this slot? It leaves booking and your list, and its screens are unpaired. It can't be undone.": (  # noqa: E501
        "この配信面を終了しますか？予約と一覧から外れ、スクリーンの接続は解除されます。元に戻せません。"
    ),
    "It's in an application. Remove it there first.": (
        "申込書に入っています。先に申込書から外してください。"
    ),
    "In the playlist of": "プレイリストに入っています：",
    "Booked:": "予約されています：",
    "{number} (until {day})": "{number}（{day}まで）",
    "It's booked, so it can't be deleted until the booking ends.": (
        "予約されているため、掲載が終わるまで削除できません。"
    ),
    "It's in a playlist. Take it out there first.": (
        "プレイリストに入っています。先にプレイリストから外してください。"
    ),
    "Ready for screens": "配信可能",
    "No video yet": "動画なし",
    "A creative is a video with layers on it, such as a QR code or a question. Once it is ready to book, you can offer it to an owner's screens and web pages.": "広告は、QRコードや質問などのレイヤーを重ねた動画です。予約できる状態にすると、オーナーが管理するスクリーンやWebページへの広告掲載を申し込めます。",  # noqa: E501
    (
        "A video here can carry layers, such as a QR code or a question. "
        "Once it is ready, you can put it in your own slots' playlists."
    ): (
        "QRコードや質問などのレイヤーを重ねられます。準備ができたら、自分の配信面のプレイリストに入れられます。"
    ),
    "Page not found": "ページが見つかりません",
    "This address doesn't lead to a page. It may have been mistyped, or the page moved.": (
        "このアドレスのページはありません。入力の誤りか、ページが移動した可能性があります。"
    ),
    "Back to Overview": "ホームへ戻る",
    "This device now has a passkey.": "この端末にパスキーを追加しました。",
    "Choose another device in your browser's dialog to keep the passkey on your phone; then you can sign in on both.": (  # noqa: E501
        "ブラウザーの画面で「別の端末」を選ぶと、パスキーをスマートフォンに保存でき、パソコンでもスマートフォンでもサインインできます。"
    ),
    "Overview": "ホーム",
    "Account": "アカウント",
    "Menu": "メニュー",
    "Viewing only": "閲覧のみ",
    "You are viewing {org} as its admin sees it. Nothing can be changed.": (
        "{org} の画面を、その管理者と同じように見ています。変更はできません。"
    ),
    "End viewing": "閲覧を終了",
    "You are only viewing {org}: nothing can be changed.": (
        "{org} を見ているだけのため、変更はできません。"
    ),
    "You are viewing {org}. End it to work as the operator.": (
        "{org} を閲覧中です。運営者として作業するには、閲覧を終了してください。"
    ),
    "View": "閲覧",
    "View as this organisation": "この組織として見る",
    "The QR code {name} leads nowhere: give it a link.": (
        "QRコード {name} のリンク先がありません。リンク先を設定してください。"
    ),
    "The question {name} has no choices to answer with.": (
        "質問 {name} に選択肢がありません。"
    ),
    "{name} can't be used: add weather and news as widgets in a playlist.": (
        "{name}は使えません。プレイリストにウィジェットの天気かニュースを追加します。"
    ),
    "Activity": "利用状況",
    "Members {n}": "メンバー {n}人",
    "Slots {n}": "配信面 {n}",
    "IOs received {n}": "受けた広告掲載申込 {n}",
    "IOs sent {n}": "送った広告掲載申込 {n}",
    "Last used {day}": "最終利用 {day}",
    "Not used yet": "まだ使われていません",
    "Views of organisations": "閲覧の記録",
    "Staff": "スタッフ",
    "Started": "開始",
    "Still viewing": "閲覧中",
    "No organisation has been viewed yet.": "まだどの組織も閲覧されていません。",
    "Your organisation is waiting for the operator's approval.": "あなたの組織は運営者の承認を待っています。",  # noqa: E501
    "This page is for the {side} side, which your organisation doesn't hold.": (
        "このページは{side}のものです。あなたの組織は{side}として登録されていません。"
    ),
    "Ask to add the {side} side": "{side}の追加を申請する",
    "This page is for the operator's staff.": "このページは運営スタッフ専用です。",
    "Only your organisation's admins can open this page.": (
        "このページは組織の管理者だけが開けます。"
    ),
    "Help": "ヘルプ",
    "Contents": "目次",
    "Note:": "注意：",
    "Held for the IOs you have sent, including days not aired yet.": (
        "送った広告掲載申込のために確保している金額です。まだ放映していない日の分も含みます。"
    ),
    "Still to come": "これから受け取る金額",
    "Earned today": "今日の収益",
    "Total {total} − fee {fee}": "総額 {total} − 手数料 {fee}",
    "Still to air and being checked, together.": "放映待ちと確認中の合計です。",
    "Some days being checked have no amount until the check.": (
        "確認中の日の一部は、確認が済むまで金額が決まりません。"
    ),
    "Find a slot and book it": "配信面を探して予約する",
    "Send the IO to the owner": "広告掲載申込をオーナーに送る",
    "Skip to content": "本文へ移動",
    "Phones are not supported. Please use a computer or a tablet.": "スマートフォンには対応していません。パソコンかタブレットでお使いください。",
    "{n} need you": "{n}件の対応が必要",
    "Amount known after the check": "金額は確認後",
    "Message": "メッセージ",
    "Requested by": "申請者",
    "Enter a reason.": "理由を入力してください。",
    "That user belongs to an organisation.": "このユーザーはすでに組織に属しています。",
    "This link is invalid or has expired.": "このリンクは無効か、有効期限が切れています。",
    "You can't remove yourself.": "自分自身を削除することはできません。",
    # integration
    "Integration": "連携",
    "Connect your member app: a member who scans one of your screens lands on your scan page, signed in, and gets the advertiser's coupon.": "会員アプリと連携します。スクリーンをスキャンした会員は、ログインした状態でスキャンページに移動し、広告主のクーポンを受け取れます。",  # noqa: E501
    "Scan page URL": "スキャンページのURL",
    "Currency": "通貨",
    "Turn on": "オンにする",
    "API base": "APIのベースURL",
    "Rotate key": "キーを再発行",
    "Copy it now: it isn't shown again.": "今すぐコピーしてください。再表示されません。",
    "The integration is already on.": "連携はすでにオンです。",
    "The scan page must be an https URL without a #fragment.": (
        "スキャンページは#フラグメントのないhttpsのURLにしてください。"
    ),
    "For owners who sell the advertiser's products and have a member app or site. Others don't need it.": (  # noqa: E501
        "広告主の商品を自店で販売し、会員アプリや会員サイトをお持ちのオーナー向けです。それ以外の方は設定不要です。"
    ),
    "Coupon fields": "クーポンの項目",
    "What your till needs to know about a coupon. Advertisers fill these in when they offer one, and your server gets them with it.": (
        "クーポンについてレジに必要な情報です。広告主がクーポンを付けるときに入力し、クーポンと一緒にサーバーへ届きます。"
    ),
    "Key": "キー",
    "Format": "形式",
    "Text": "文字",
    "Whole number": "整数",
    "Digits": "数字（桁数指定）",
    "{n} digits": "数字{n}桁",
    "Required": "必須",
    "Yes": "はい",
    "No": "いいえ",
    "Remove {name}? Applications already sent keep theirs.": (
        "「{name}」を削除しますか？送信済みの申込には影響しません。"
    ),
    "Example for your developers": "開発担当者向けの例",
    "Number of digits (for Digits)": "桁数（数字の場合）",
    "Add a field": "項目を追加",
    "Give the field a name of 1 to 40 characters.": (
        "項目名を1〜40文字で入力してください。"
    ),
    "A key is 1 to 32 small letters, digits and _, starting with a letter.": (
        "キーは英小文字で始まる、英小文字・数字・_の1〜32文字にしてください。"
    ),
    "Choose a format.": "形式を選んでください。",
    "Say how many digits: 1 to 32.": "桁数を1〜32で入力してください。",
    "That key is already used.": "そのキーはすでに使われています。",
    "At most 10 fields.": "項目は10個までです。",
    "{name}: this owner needs it for a coupon.": (
        "{name}：このオーナーのクーポンには必要です。"
    ),
    "{name}: at most {n} characters.": "{name}：{n}文字以内で入力してください。",
    "{name}: enter {n} digits.": "{name}：{n}桁の数字を入力してください。",
    "{name}: enter a whole number.": "{name}：整数を入力してください。",
    "This owner's till needs the fields marked required, if you offer a coupon.": (
        "クーポンを付ける場合、「必須」の項目はこのオーナーのレジに必要です。"
    ),
    "Coupon details": "クーポンの詳細",
    "Guide for developers": "開発者向けガイド",
    "The old key works until {time}.": "以前のキーは{time}まで使えます。",
    "Stop the old key now": "以前のキーを今すぐ止める",
    "Stop the old key now? Anything still using it stops working.": (
        "以前のキーを今すぐ止めますか？まだ使っているシステムは動かなくなります。"
    ),
    "Coupons members can still use: {n}. Their use can't be reported once it is off.": (
        "会員がまだ使えるクーポン：{n}枚。オフにすると、利用を報告できなくなります。"
    ),
    "Site name": "サイト名",
    "Sample for empty screens": "空のスクリーンのサンプル",
    "Plays on owners' screens that have nothing else to play. Only your own organisation's ads can"
    " be chosen.": (
        "オーナーが管理するスクリーンに流すものがないときに、代わりに流します。選べるのは自社の広告だけです。"
    ),
    "Enter a name.": "名前を入力してください。",
    "Enter a site, like example.com.": "example.com のように、ウェブサイトのアドレスを入力してください。",
    "No such site.": "そのウェブサイトはありません。",
    "This site is locked while a slot on it has sales still to come.": (
        "これから販売が残っている配信面がある間は、このウェブサイトを外せません。"
    ),
    "This site is locked while a day of a slot's sales waits to settle.": (
        "精算を待っている日がある配信面がある間は、このウェブサイトを外せません。"
    ),
    "Site": "サイト",
    "Operator's email": "運営者のメール",
    "Can't be changed later.": "あとから変更できません。",
    "Set up": "はじめる",
    "Setup code": "セットアップコード",
    "In the server's log when it starts, or PROMOREEL_SETUP_TOKEN.": (
        "サーバーの起動時のログ、または PROMOREEL_SETUP_TOKEN にあります。"
    ),
    "That setup code isn't right.": "セットアップコードが違います。",
    "Choose a currency.": "通貨を選んでください。",
    "Choose a timezone.": "タイムゾーンを選んでください。",
    "An owner needs a name.": "オーナーには名前が必要です。",
    "No such owner.": "そのオーナーは見つかりません。",
    "The integration is off.": "連携はオフです。",
    "Your slots have bookings running. Turn it on when they end.": "配信面に進行中の広告掲載申込があります。終了してからオンにしてください。",  # noqa: E501
    "Only an active owner can turn the integration on.": "連携をオンにできるのは有効なオーナーのみです。",  # noqa: E501
    # slots
    "Slots": "配信面",
    "Creatives": "広告",
    "Last saved": "最終保存",
    "Versions": "バージョン",
    "Video": "動画",
    "Unsaved changes": "保存していない変更があります",
    "Not saved yet": "まだ保存していません",
    "You have no creatives yet. Make one with “New creative”.": "広告はまだありません。「新しい広告」から作ります。",  # noqa: E501
    "New creative": "新しい広告",
    "Sign in again.": "もう一度サインインしてください。",
    "The project is too large to save (20 MB at most).": (
        "プロジェクトが大きすぎて保存できません（最大20 MB）。"
    ),
    "The project could not be saved.": "広告を保存できませんでした。",
    "The template is too large to save (256 KB at most).": (
        "テンプレートが大きすぎて保存できません（最大256 KB）。"
    ),
    "A template's pictures must come from your library.": (
        "テンプレートの画像は、ライブラリのものを使ってください。"
    ),
    "Save as a template": "テンプレートとして保存",
    "Everyone in your organisation can start from it."
    " Dates and deadlines go into the next creative as they are.": (
        "組織の全員が使えます。日付や期限は、次の広告にもそのまま入ります。"
    ),
    "Everyone in your organisation can start from it."
    " Dates and deadlines go into the next video as they are.": (
        "組織の全員が使えます。日付や期限は、次の動画にもそのまま入ります。"
    ),
    "Template name": "テンプレート名",
    "Delete “{name}”? What was made from it stays as it is.": (
        "「{name}」を削除しますか？このテンプレートから作ったものはそのまま残ります。"
    ),
    "The template could not be saved.": "テンプレートを保存できませんでした。",
    "Give the template a name (100 characters at most).": (
        "テンプレートに名前を付けてください（100文字まで）。"
    ),
    "Your organisation has 30 templates. Delete one first.": (
        "組織のテンプレートは30件までです。先に1件削除してください。"
    ),
    # the design page and its plugin
    "The design editor isn't built.": "デザインエディタがビルドされていません。",
    "Saves your changes, then makes a version that bookings play. Making it costs nothing and sends nothing to an owner.": "変更を保存してから、予約で流れるバージョンを作ります。作るだけでは費用はかからず、オーナーにも何も届きません。",  # noqa: E501
    "Saves your changes, then makes a version that your screens play.": "変更を保存してから、あなたのスクリーンで流れるバージョンを作ります。",  # noqa: E501
    "Creative name": "広告名",
    "The ad at {time} s": "{time}秒の画面",
    "Text {name}: {text}": "テキスト「{name}」：{text}",
    "The editor isn't shown while viewing.": "閲覧中は編集画面を開けません。",
    "{in}–{out} s": "{in}〜{out}秒",
    "Video: {name} ({seconds} s)": "動画：{name}（{seconds}秒）",
    "Layers: {n}": "レイヤー：{n}個",
    "Question {name}: {question} ({choices})": "質問「{name}」：{question}（{choices}）",
    "Make it bookable": "予約できる状態にする",
    "Make a new version": "新しいバージョンを作る",
    "Back to editing": "編集に戻る",
    "The server didn't take it ({status}). Your work is still here: try again in a moment.": (
        "サーバーが受け付けませんでした（{status}）。作業内容はそのまま残っています。少し待ってから、もう一度お試しください。"
    ),
    "It still has its first name: bookings and reports show it,"
    " so give it one here.": (
        "名前が最初のままです。予約やレポートに表示されるので、ここで名前を付けてください。"
    ),
    "QR code {name} opens {url}": "QRコード「{name}」のリンク先：{url}",
    "QR code {name} opens the creative's link {url}": (
        "QRコード「{name}」のリンク先：{url}（広告のリンク先）"
    ),
    "QR code {name} has no link": "QRコード「{name}」にはリンク先がありません",
    "Book this version": "このバージョンで予約する",
    "Remove it": "削除する",
    "It couldn't be read.": "読み込めませんでした。",
    "Pick a video from your library first.": "先にライブラリから動画を選んでください。",
    "{src} wasn't uploaded. Try again.": (
        "{src} がアップロードされていません。もう一度お試しください。"
    ),
    "{src}: the font's licence is missing.": "{src}: フォントのライセンスがありません。",
    "Only files from your library can be used, not {src}.": (
        "使えるのはライブラリのファイルだけです（{src}）。"
    ),
    "The click-through is not an http(s) URL.": "リンク先がhttp(s)のURLではありません。",
    "This video can't be read.": "この動画は読み込めません。",
    "This image can't be read.": "この画像は読み込めません。",
    "Saved automatically": "自動保存済み",
    "Saving…": "保存中…",
    "Bookable version: {time}": "予約できるバージョン: {time}",
    "Bookings play the version of {time} (later changes aren't in it)": (
        "予約で流れるのは {time} のバージョンです（その後の変更は未反映）"
    ),
    "Made a version you can book.": "予約できるバージョンを作りました。",
    "Try again": "もう一度試す",
    "To check first: {n}": "作る前の確認：{n}件",
    (
        "Your sign-in has ended. Sign in again in another tab, then try again:"
        " your work is still here."
    ): (
        "サインインの期限が切れました。別のタブでサインインし直してから、もう一度お試しください。"
        "作業内容はそのまま残っています。"
    ),
    "Sign in (opens a new tab)": "サインイン（新しいタブで開きます）",
    "Check: still the words it was added with": "注意：追加したときの言葉のままです",
    "Check: it covers the whole video, which stays hidden behind it": (
        "注意：動画全体を覆い、動画は後ろに隠れたままです"
    ),
    "Ready to book": "予約できるようになりました",
    "Ready for your screens": "配信できるようになりました",
    "The server couldn't be reached. Your work is still here: check the connection and try again.": (
        "サーバーにつながりませんでした。作業内容はそのまま残っています。接続を確かめて、もう一度お試しください。"
    ),
    "A font couldn't be uploaded: {why}": "フォントをアップロードできませんでした：{why}",
    "An image couldn't be uploaded: {why}": "画像をアップロードできませんでした：{why}",
    "Each booking plays the version it was booked with: bookings already sent keep theirs,"
    " and later edits reach none until a new version is booked.": (
        "予約では、予約したときのバージョンが流れます。すでに送った予約はそのままで、以降の変更は新しいバージョンで予約するまで流れません。"
    ),
    "This version was already made; you can book it.": (
        "このバージョンは作成済みです。予約できます。"
    ),
    "Put on screens": "スクリーンに出す",
    "Saved. Add it to a slot's playlist; where it already plays, the screens update.": (
        "保存しました。配信面のプレイリストに追加してください。再生中のスクリーンは更新されます。"
    ),
    "Pick the creative's video first.": "先に広告の動画を選んでください。",
    "Your videos": "動画ライブラリ",
    "Your images": "画像ライブラリ",
    "Untitled": "無題の広告",
    "Untitled video": "無題の広告",
    "Put changes on screens": "変更をスクリーンに出す",
    "Newest version: {time}": "最新のバージョン：{time}",
    "Screens play the version of {time} (later changes aren't in it)": (
        "スクリーンでは {time} のバージョンが流れています（その後の変更は入っていません）"
    ),
    "Changed, not on screens yet": "未反映の変更あり",
    "Upload a video…": "動画をアップロード…",
    "Upload an image…": "画像をアップロード…",
    "Uploading {name}…": "{name} をアップロードしています…",
    "More": "もっと見る",
    "Nothing here yet.": "まだ何もありません。",
    "Saving the project…": "広告を保存しています…",
    "Uploading images and fonts: {done} of {total}…": (
        "画像とフォントをアップロードしています：{total}件中{done}件…"
    ),
    "Making the version…": "バージョンを作成しています…",
    "This is already on your screens: nothing in the video changed.": "この内容はもうスクリーンに出ています。広告に変わりはありません。",  # noqa: E501
    "This version couldn't be made:": "このバージョンを作成できませんでした：",
    "Close": "閉じる",
    "Open saved creatives from the Creatives page.": "保存した広告は広告ページから開いてください。",
    "This creative's project couldn't be opened, so it wasn't changed.": (
        "この広告のプロジェクトを開けなかったため、変更していません。"
    ),
    "Back to your creatives": "広告一覧に戻る",
    "Video name": "広告の名前",
    (
        "It still has its first name: give it one here, so you can find it in your videos and"
        " playlists."
    ): (
        "名前が最初のままです。広告一覧やプレイリストで見分けられるよう、ここで名前を付けてください。"
    ),
    "Pick a video first.": "先に動画を選んでください。",
    "Saving the video…": "広告を保存しています…",
    "Open saved videos from the Videos page.": "保存した広告は広告ページから開いてください。",
    "This video's project couldn't be opened, so it wasn't changed.": (
        "この広告のプロジェクトを開けなかったため、変更していません。"
    ),
    "Back to your videos": "広告一覧に戻る",
    "The request could not be read.": "リクエストを読み取れませんでした。",
    "Not found.": "見つかりません。",
    "Only PNG, JPEG, WebP, SVG, WOFF2, TTF and MP4 files can be used.": (
        "使用できるのはPNG、JPEG、WebP、SVG、WOFF2、TTF、MP4のファイルのみです。"
    ),
    "A video is larger than 500 MB.": "500 MBを超える動画があります。",
    "A file is larger than 10 MB.": "10 MBを超えるファイルがあります。",
    "Uploads are full (5 GB). Delete files you no longer use.": (
        "アップロードの上限（5 GB）に達しました。使っていないファイルを削除してください。"
    ),
    "The file doesn't match its name.": "ファイルの内容が名前と一致しません。",
    "This SVG has scripts or links in it and can't be used.": (
        "このSVGにはスクリプトまたはリンクが含まれているため使用できません。"
    ),
    "This SVG has parts the editor can't show. Save it as plain SVG and try again.": (
        "このSVGには編集画面で表示できない部分があります。通常のSVGとして保存し直してお試しください。"
    ),
    "The upload didn't arrive. Try again.": (
        "アップロードが届きませんでした。もう一度お試しください。"
    ),
    "Only videos and images go in the library.": "ライブラリに入れられるのは動画と画像のみです。",
    "The file's size or length couldn't be read.": (
        "ファイルのサイズまたは長さを読み取れませんでした。"
    ),
    "Slot": "配信面",
    "New slot": "新しい配信面",
    "Create": "作成",
    "Save": "保存",
    "Notices": "お知らせ",
    "Messages": "スクリーンメッセージ",
    "Shows on screens only, not on web pages.": "スクリーンだけに表示されます。Webページには出ません。",
    "Send a message to screens": "スクリーンにメッセージを出す",
    "Enter the message.": "メッセージを入力してください。",
    "Type of message": "メッセージの種類",
    "Choose the type of message.": "メッセージの種類を選んでください。",
    "Danger": "危険",
    "Caution": "注意",
    "Information": "案内",
    "The first line shows large.": "1行目が大きく出ます。",
    "Choose how long.": "表示する時間を選んでください。",
    "At most {n} lines.": "{n}行以内で入力してください。",
    "Choose how it shows.": "表示方法を選んでください。",
    "Choose where.": "表示する場所を選んでください。",
    "No such message.": "そのメッセージはありません。",
    "{n} minutes": "{n}分",
    "1 hour": "1時間",
    "{n} hours": "{n}時間",
    "Full screen, ads stop": "全画面（広告は止まります）",
    "L-shaped band, ads continue": "L字の帯（広告は続きます）",
    "Until {time}": "{time}まで",
    "From the operator": "運営者から",
    "Every screen": "すべてのスクリーン",
    "Received by {n} of {m} screens": "{m}台中{n}台が受信",
    "Not yet:": "未受信：",
    "and {n} more": "ほか{n}台",
    "Sent by {who}, {time}": "送信：{who}、{time}",
    "Take down": "表示を終える",
    "Show on {n} connected screens?": "接続中のスクリーン{n}台に表示しますか？",
    "Ads stop.": "広告は止まります。",
    "Ads stop on every owner's screens.": "どのオーナーが管理するスクリーンでも広告が止まります。",
    "Send message": "送信",
    "Where": "場所",
    "Choose": "選択",
    "How long": "表示時間",
    "Continue": "次へ",
    "Silent, and needs the internet. It adds to alarms and official alerts;"
    " it does not replace them.": (
        "音は出ません。インターネット接続が必要です。警報や公的な緊急情報の代わりにはなりません。"
    ),
    "News": "ニュース",
    "The News widget shows this feed's headlines and descriptions.": (
        "ウィジェットのニュースに、このフィードの見出しと説明が出ます。"
    ),
    "Feed address (RSS)": "フィードのアドレス（RSS）",
    "This address can't be used.": "このアドレスは使えません。",
    "At most {n} characters.": "{n}文字までです。",
    "When a playlist has a video with {names} in it, its text is changed here.": (
        "番組表に {名前} の入った広告があると、ここで文字を変えられます。"
    ),
    "Weather": "天気",
    "Choose a widget.": "ウィジェットを選んでください。",
    "Widgets are for screens.": "スクリーンの配信面だけで使えます。",
    "Needs a screen whose venue has a prefecture.": "スクリーンの設置場所（都道府県）が必要です",
    "Needs a news feed in Settings.": "設定でニュースのフィードが必要です",
    "That board isn't one of yours.": "この掲示板は見つかりません。",
    "Venues": "設置場所",
    "Venue": "設置場所",
    "Venue name": "設置場所名",
    "Prefecture": "都道府県",
    "City": "市区町村",
    "Street and building": "番地・建物",
    "Map": "地図",
    "1 venue is not on the map.": "1か所は地図に表示されていません。",
    "{n} venues are not on the map.": "{n}か所は地図に表示されていません。",
    "Drag the pin, or tap the map, to put it right.":
        "ピンを動かすか、地図をタップして位置を合わせてください。",
    "We couldn't find this address. Tap the map to place the pin.":
        "住所が見つかりません。地図をタップしてピンを置いてください。",
    "This is the middle of the town. Move the pin to the right place.":
        "町の中心を表示しています。ピンを正しい位置に動かしてください。",
    "The pin is far from the address. Please check both.":
        "ピンが住所から離れています。両方を確認してください。",
    "Filled in the address from the pin. Check it, and add the number.":
        "ピンの位置から住所を入力しました。確認して、番地を追加してください。",
    "Put the pin in Japan.": "ピンは日本国内に置いてください。",
    "Venue type": "種類",
    "Venue types": "設置場所の種類",
    "Japanese name": "日本語名",
    "English name": "英語名",
    "No such venue type.": "その種類はありません。",
    "Delete this venue type? Its venues are left with no type.": "この種類を削除しますか？使っている設置場所は種類なしになります。",  # noqa: E501
    "A venue type needs a Japanese and an English name.": "種類には日本語名と英語名が必要です。",
    "About the venue": "設置場所の紹介",
    "Photo": "写真",
    "Remove the photo": "写真を外す",
    "Delete venue": "設置場所を削除",
    "Advertisers do not see this venue: no slot on sale is in it.": "販売中の配信面が入っていないため、広告主には表示されません。",  # noqa: E501
    "Pair a screen here on a slot's Screens tab.": "配信面の「スクリーン」タブで、ここにスクリーンを追加してください。",  # noqa: E501
    "Find a slot": "配信面を探す",
    "All venues": "すべての設置場所",
    "Any": "すべて",
    "From {price}": "{price}から",
    "Full · free from {m}/{y}": "満枠 · {m}月から空きあり",
    "Not sold by the month": "月単位の販売なし",
    "Address or station": "住所または駅",
    "About {d}": "約{d}",
    "Nearest to {place} first": "{place}から近い順",
    "Nearest to the address you entered first": "入力した住所から近い順",
    "Nearest to the centre of {place} first": "{place}の中心から近い順",
    "Show venues farther than {d} too ({n})": "{d}より遠い設置場所も表示（{n}件）",
    "No venues within {d}.": "{d}以内に設置場所はありません。",
    "Nothing found. Enter a station, or an address starting with its city.":
        "見つかりませんでした。駅名か、市区町村からの住所を入力してください。",
    "Nothing matches. Clear a filter to see more.":
        "該当するものはありません。条件を外してください。",
    "Hours": "時間",
    "Price": "料金",
    "Full": "満枠",
    "Not sent yet": "未送信",
    "Sent IOs": "送信済み",
    "Choose your usual ad. The owner checks it, and it runs on any day you set nothing else.":
        "通常放映の広告を選んでください。オーナーが確認し、何も設定していない日に流れます。",
    "Make an ad first, then come back: this month waits in your IOs.":
        "先に広告を作ってください。この月は広告掲載申込に残ります。",
    "Use this ad": "この広告にする",
    "Change the ad": "広告を変える",
    "Choose an ad before sending.": "送信する前に広告を選んでください。",
    "That month was just taken. Pick another.":
        "その月は満枠になりました。別の月を選んでください。",
    "Add a venue": "設置場所を追加",
    "Add a venue first.": "先に設置場所を追加してください。",
    "An admin adds venues.": "設置場所は管理者が登録します。",
    "Where will ads show?": "広告をどこに表示しますか？",
    "Web pages": "Webページ",
    "Screen slot": "スクリーンの配信面",
    "Operator's approval": "運営者の承認",
    "Pairing": "ペアリング",
    "Use web pages instead": "Webページにする",
    "Waiting for the operator to approve the slot.": "運営者による配信面の承認を待っています。",
    "Set up its content while you wait": "待つ間に内容を設定する",
    "On a device plugged into the TV, open this address in a current browser such as Chrome:": "テレビにつないだ機器で、Chromeなど最新のブラウザを使い、このアドレスを開きます:",  # noqa: E501
    "It shows a QR code and a code.": "QRコードとコードが表示されます。",
    "Scan the QR code with your phone, signed in to this account.": "このアカウントでサインインしたスマートフォンで、QRコードを読み取ります。",  # noqa: E501
    "No phone? Enter the TV's code here": "スマートフォンがなければ、テレビのコードをここで入力します",  # noqa: E501
    "Your screen is connected.": "スクリーンがつながりました。",
    "Your web slot is waiting for the operator's approval.": "Webページの配信面は運営者の承認待ちです。",  # noqa: E501
    "Go to home": "ホームへ",
    "See your screen": "スクリーンを見る",
    "Screens are at this venue: {names}.": "この設置場所にはスクリーンがあります: {names}。",
    "None": "なし",
    "Where your screens are. Advertisers browse venues to find slots; every field but the name is optional.": "スクリーンのある場所です。広告主は設置場所から配信面を探します。名前以外は任意です。",  # noqa: E501
    "A venue needs a name.": "設置場所の名前を入力してください。",
    "Choose a prefecture.": "都道府県を選んでください。",
    "Choose a venue type.": "種類を選んでください。",
    "About the venue is at most 400 characters.": "設置場所の紹介は400文字までです。",
    "Upload the photo again.": "写真をもう一度アップロードしてください。",
    "No such venue.": "その設置場所はありません。",
    "Advertisers": "広告主の数",
    "Kinds": "時間帯",
    "Price per day": "1日の料金",
    "Price per week": "1週間（月〜日）の料金",
    "Price per month": "1か月（暦月）の料金",
    "Day": "日",
    "Week": "週",
    "Month": "月",
    "Timezone": "タイムゾーン",
    "Not offered": "提供なし",
    "Leave a price blank to not offer it. Nothing sells until you set advertisers.": (
        "料金を空欄にすると提供しません。広告主の数を決めるまで販売しません。"
    ),
    "Waiting for approval": "承認待ち",
    "No slots are waiting.": "承認待ちの配信面はありません。",
    "You have no slots yet.": "配信面はまだありません。",
    "Page snippet": "ページ用スニペット",
    "Paste this where this slot should appear on your page.": (
        "この配信面を表示したい場所にこれを貼り付けてください。"
    ),
    "Screens": "スクリーン",
    "Screen": "スクリーン",
    "Last address": "最後の接続元アドレス",
    "Allowed addresses": "許可するアドレス",
    "Any address may connect.": "どのアドレスからでも接続できます。",
    "Address or range": "アドレスまたは範囲",
    "Allow current address": "現在のアドレスを許可",
    "Allow": "許可",
    "Refused {ip} at {at} ({n} tries)": "{ip} からの接続を拒否しました（最終 {at}、{n} 回）",
    "Other addresses get no updates; the screen keeps playing.": (
        "ほかのアドレスからは更新が届きません（再生は続きます）。"
    ),
    "Enter an address or a range, like 203.0.113.24 or 203.0.113.0/24.": (
        "アドレスまたは範囲を入力してください（例: 203.0.113.24、203.0.113.0/24）。"
    ),
    "No such screen.": "そのスクリーンはありません。",
    "Changes to screen addresses": "スクリーンの許可アドレスの変更",
    "Change": "変更",
    "By": "変更者",
    "Allowed": "許可",
    "Removed": "削除",
    "No changes yet.": "変更はまだありません。",
    "No screens yet.": "スクリーンはまだありません。",
    "Paired": "ペアリング日時",
    "Last seen": "最終接続",
    "Never": "まだなし",
    "Online": "オンライン",
    "No connection since {time}": "接続なし（{time}から）",
    "{day} {start}–{end} no connection ({what})": "{day} {start}〜{end} 接続なし（{what}）",
    "played the saved list": "保存したリストで再生",
    "own videos only": "自分の広告のみ",
    "nothing to play": "再生なし",
    "New screen": "新しいスクリーン",
    "Give the screen a name.": "スクリーンに名前を付けてください。",
    "Pair a new device": "端末を替える",
    "Waiting for the screen to connect.": "スクリーンの接続を待っています。",
    "Waiting for the screen…": "スクリーンを待っています…",
    "The screen didn't connect. Check it is on and shows a code, then scan again.": (
        "スクリーンに接続できませんでした。電源が入りコードが表示されているか確認して、もう一度読み取ってください。"
    ),
    "That code is not valid. Check it and try again.": (
        "コードが正しくありません。確認してもう一度入力してください。"
    ),
    "Finish setup on a computer first.": "先にパソコンで設定を済ませてください。",
    "Choose…": "選んでください",
    "{slot} (waiting for approval)": "{slot}（承認待ち）",
    "Connected to {slot}.": "{slot} に接続しました。",
    "You can close this page now.": "このページは閉じてかまいません。",
    "Not done yet: {list}": "未完了: {list}",
    "a venue": "設置場所",
    "Too many wrong codes. Try again in a few minutes.": (
        "コードの誤りが続きました。数分後にもう一度お試しください。"
    ),
    "Connected to {org} · {slot}.": "{org}・{slot} に接続しました。",
    "{slot} · Waiting for the operator's approval": "{slot} · 運営者の承認待ちです",
    "{slot} · Not approved": "{slot} · 承認されませんでした",
    "Disconnect": "接続を解除",
    "Connect the screen showing {code}?": "{code} と表示されているスクリーンを接続しますか？",
    "{name}: nothing to play": "{name}（再生するものはありません）",
    "Can't play here": "この場所では再生できません",
    "This screen isn't allowed on this network. Connect it to an allowed one, or ask the owner.": (
        "このスクリーンは、いまのネットワークでは許可されていません。許可されたネットワークにつなぐか、オーナーにお問い合わせください。"
    ),
    "Programme": "番組表",
    "Repeats every {s} s": "{s} 秒ごとに繰り返し",
    "Move it by a number of places.": "動かす数を数字で指定してください。",
    "+ New playlist": "＋ プレイリストを作る",
    "Usual playlist": "通常のプレイリスト",
    "Plays in every hour no other playlist is assigned to.": "ほかのプレイリストを割り当てていない時間に流れます。",
    "Every hour is painted with another playlist.": "どの時間も別のプレイリストで塗られています。",
    "Nothing in it yet, so the usual playlist plays in its hours.": (
        "まだ広告がないため、塗った時間には通常のプレイリストが流れます。"
    ),
    "Add videos": "広告を追加",
    "made {m}/{d}": "{m}/{d} 作成",
    "Undo": "元に戻す",
    "Remove this playlist": "このプレイリストを削除",
    "{s} s": "{s}秒",
    "{m}/{d} ({wd}) {h}:00": "{m}/{d}（{wd}）{h}:00",
    "Playlist: {name}": "プレイリスト：{name}",
    "{name} (no videos yet, so the usual playlist)": (
        "{name}（広告がないため、通常のプレイリスト）"
    ),
    "{name} (no videos yet)": "{name}（広告なし）",
    "Sold: {n} of {p} positions": "販売済み：{p}広告主中{n}広告主",
    "The preview failed to load. Press the hour again.": (
        "プレビューを読み込めませんでした。もう一度マスを押してください。"
    ),
    "No sale": "販売しない",
    "The usual playlist plays at every hour. To play something else at some hours, make another playlist.": (
        "いつでも通常のプレイリストが流れます。時間ごとに変えるには、プレイリストを作ります。"
    ),
    "Playlists by day and hour": "曜日と時間ごとのプレイリスト",
    "{h}:00": "{h}時",
    "Press an hour to preview it. Pick a playlist and drag across the hours to paint it.": (
        "マスを押すとプレビューします。プレイリストを選び、時間をなぞって塗ります。"
    ),
    "A reel needs a name.": "名前を入れてください。",
    "A reel by that name already exists.": "その名前のプレイリストはすでにあります。",
    "A playlist holds at most 60 items.": "プレイリストに入れられるのは60件までです。",
    "A slot has at most 8 reels.": "プレイリストは1つの配信面に8つまでです。",
    "No such reel.": "そのプレイリストはありません。",
    "Remove {name}? Its hours go back to the usual playlist.": (
        "「{name}」を削除しますか？その時間は通常のプレイリストに戻ります。"
    ),
    "Plays {hours}, left first.": "{hours}に、左から順に流れます。",
    "Not painted yet.": "まだ塗っていません。",
    "Preview": "プレビュー",
    "The booked ads, with your playlist between them.": (
        "予約された広告の間に、プレイリストが流れます。"
    ),
    "One of the booked ads, or the playlist when nothing is booked.": (
        "予約された広告のどれか、予約がなければプレイリストを表示します。"
    ),
    "All day": "終日",
    "Add to all my slots": "すべての配信面に追加",
    "Move earlier": "前へ",
    "Move later": "後へ",
    "Nothing in the playlist yet.": "プレイリストはまだ空です。",
    "Make a video under Videos and press Put on screens in its editor; it can then be added here.": (  # noqa: E501
        "「広告」で広告を作り、編集画面で「スクリーンに出す」を押すと、ここに追加できます。"
    ),
    "On the screen, open": "スクリーンで開くアドレス:",
    "Scan with your phone, or enter this code on the slot's Screens tab.": (
        "スマートフォンで読み取るか、配信面の「スクリーン」タブでこのコードを入力してください。"
    ),
    "This device or its browser is too old to run the screen. Use a newer device.": (
        "この端末またはブラウザーが古いため、スクリーンを表示できません。新しい端末を使ってください。"
    ),
    "Offline": "オフライン",
    "This slot was not approved.": "この配信面は承認されていません。",
    "A slot needs a name.": "配信面には名前が必要です。",
    "Not a timezone.": "タイムゾーンが正しくありません。",
    "Advertisers are 1 to {n}.": "広告主の数は1〜{n}です。",
    "One advertiser fewer": "広告主を1減らす",
    "One advertiser more": "広告主を1増やす",
    "Yours after every": "あなたの番組を流す間隔",
    "1 ad": "広告1本ごと",
    "{n} ads": "広告{n}本ごと",
    "At most {n} advertisers with yours this often.": "この間隔では、広告主の数は最大{n}です。",
    "The loop, sold out": "すべて売れたときの流れ",
    "Yours": "番組",
    "Ad {n}": "広告{n}",
    "Sold out, it repeats every {t}. Places nobody buys are yours too.": (
        "すべて売れると{t}ごとに繰り返します。売れていない分にも、あなたの番組が流れます。"
    ),
    "Your content": "あなたの番組",
    "Each advertiser": "1広告主あたり",
    "At least every {t}": "少なくとも{t}ごと",
    "{p}% of the time when sold out": "すべて売れたときも全体の{p}%",
    "{m} min": "{m}分",
    "What plays, in order": "流れる順番",
    "Empty": "空き",
    "Repeats every {t}.": "{t}ごとに繰り返し。",
    "Yours next time round: {names}.": "次の回のあなたの番組: {names}。",
    "Your playlist has nothing to play yet, so only the ads play.": (
        "プレイリストに流せるものがまだないため、広告だけが流れます。"
    ),
    "Your playlist has nothing to play yet.": "プレイリストに流せるものがまだありません。",
    "Your playlist has nothing to play yet, so the screen shows the sample.": (
        "プレイリストに流せるものがまだないため、スクリーンにはサンプルが流れます。"
    ),
    "Sold until {day}. Until then, ads can't go back to playing less often once you save.": (
        "{day}まで販売済みです。それまでは、保存したあとで広告の再生回数を減らすことはできません。"
    ),
    "How the screen is shared": "スクリーンの分け方",
    "Yours plays after every 1 to 4 ads.": "あなたの番組は広告1〜4本ごとに流れます。",
    "Set at least one price.": "料金を1つ以上設定してください。",
    "Choose Screen or Web page.": "「スクリーン」か「Webページ」を選んでください。",
    "Web page": "Webページ",
    "Type": "掲載先",
    "Change type": "掲載先を変更",
    "This slot's type is locked while it has sales still to come.": (
        "これから販売が残っている間は、この配信面の掲載先を変更できません。"
    ),
    "This slot's type is locked while a day of its sales waits to settle.": (
        "精算を待っている日がある間は、この配信面の掲載先を変更できません。"
    ),
    "Remove its screens first.": "先にスクリーンを削除してください。",
    "Only a screen slot can pair screens.": "スクリーンをペアリングできるのは、掲載先がスクリーンの配信面だけです。",  # noqa: E501
    "Enter a positive amount.": "0より大きい金額を入力してください。",
    # ios: the advertiser's pages
    "Book": "予約する",
    "IOs": "掲載申込",
    "Book a slot": "配信面を予約",
    "Search": "検索",
    "Find a screen by the ID it shows": "スクリーンに出ているIDで探す",
    "No screen has that ID.": "そのIDのスクリーンはありません。",
    "First day": "開始日",
    "Length": "期間の単位",
    "Count": "数",
    "Amount": "金額",
    "Total": "合計",
    "Version": "バージョン",
    "Coupon days": "クーポンの有効日数",
    "Survey": "アンケート",
    "How many": "数",
    "Days valid": "有効日数",
    "Coupon": "クーポン",
    "With survey": "アンケートあり",
    "1 day": "1日",
    "{n} days": "{n}日",
    "1 week": "1週",
    "{n} weeks": "{n}週",
    "1 month": "1か月",
    "{n} months": "{n}か月",
    "Title": "名称",
    "Code": "コード",
    "Choose an ad": "広告を選択",
    "Optional. Only owners with the member integration issue coupons.": "任意。クーポンを発行できるのは会員連携をしているオーナーだけです。",  # noqa: E501
    "Unsent drafts": "未提出の申込書",
    "1 line": "明細1件",
    "{n} lines": "明細{n}件",
    "Review and send": "申込書を見る",
    "No coupon here": "クーポンなし",
    "Book another slot": "別の配信面を予約",
    (
        "Sending holds {amount} on your card {card} until {owner} answers. "
        "If they decline, or don't answer in time, the hold is released."
    ): (
        "送信すると、{owner} が回答するまでカード{card}で{amount}を確保します。"
        "却下された場合や期限までに回答がない場合は、確保は解除されます。"
    ),
    "Send and hold {amount}": "広告掲載を申し込む（{amount}を確保）",
    "Draft": "申込書",
    "That time is already in your application.": "その期間はすでに申込書にあります。",
    "In your application": "追加済み",
    "Nothing is on sale here.": "ここで販売中のものはありません。",
    "Show": "表示",
    "Your usual ad": "通常放映の広告",
    "Insertion orders": "広告掲載申込一覧",
    "Accepted": "承認済み",
    "Declined": "却下",
    "Scheduled": "予定",
    "On air": "放映中",
    "Settling": "精算中",
    "No IOs yet.": "まだ広告掲載申込はありません。",
    "Expired": "期限切れ",
    "Withdrawn": "取り下げ",
    "Number": "申込番号",
    "No. {number}": "申込番号 {number}",
    "Sent": "送信日",
    "You have no IOs yet.": "広告掲載申込はまだありません。",
    "Period": "期間",
    "Offer": "特典",
    "Reference": "参照番号",
    "Note": "メモ",
    "Values": "値",
    "Send": "広告掲載を申し込む",
    "Withdraw": "取り下げる",
    "Withdraw this application?": "この広告掲載申込を取り下げますか？",
    "End this booking": "掲載を終了",
    "End it now? The ad stops playing, and today's plays aren't counted in the results.": (
        "今すぐ終了しますか？広告の放映が止まり、今日の放映は結果に数えられません。"
    ),
    "Stop {name}? It stays off this application.": "「{name}」を止めますか？この申込では元に戻せません。",
    "Expires": "回答期限",
    "changed by the owner": "オーナーが変更",
    "No lines yet. Book a slot to add one.": (
        "明細はまだありません。配信面を予約して追加してください。"
    ),
    "day": "日",
    "week": "週",
    "month": "月",
    "(nothing)": "（なし）",
    # ios and booking errors
    "Choose 1 to {max} {kind}s.": "{kind}は1〜{max}の範囲で選んでください。",
    "A week starts on a Monday.": "週は月曜日から始まります。",
    "A month starts on the 1st.": "月は1日から始まります。",
    "This slot isn't offered by the {kind}.": "この配信面は{kind}単位では販売していません。",
    "That slot isn't for sale.": "この配信面は販売していません。",
    "Choose one of your ads.": "ご自身の広告を選んでください。",
    "The first day must be after today.": "開始日は明日以降にしてください。",
    # the schedule of an accepted line (schedule.py)
    "Schedule": "放映スケジュール",
    "Let this advertiser schedule its own ads": "この広告主に放映スケジュールを任せる",
    "Its new ads play without your approval. You can stop any of them.": (
        "新しい広告も確認なしで放映されます。いつでも止められます。"
    ),
    "You can swap the videos at any time.": "広告はいつでも入れ替えられます",
    "Turn the schedule off": "放映スケジュールをオフにする",
    "Stop this ad": "この広告を止める",
    "Usual ad": "通常放映",
    "Usual ad: {ad}": "通常放映の広告：{ad}",
    "Every {day}": "毎週{day}曜日",
    "As every week": "毎週の設定に戻す",
    "Tap a weekday for every week, a date for that day only."
    " Choose several and they take turns.": (
        "曜日で毎週の、日付でその日だけの広告を選びます。複数選ぶと順番に流れます。"
    ),
    "Stopped by the owner: {ads}": "オーナーが止めた広告：{ads}",
    "The owner has turned your schedule off, so the usual ad plays.": (
        "オーナーが放映スケジュールをオフにしたため、通常放映の広告が流れます。"
    ),
    "Scans by ad": "広告別のスキャン",
    "From {day}": "{day}から",
    "The owner hasn't let you schedule ads here.": (
        "この配信面では放映スケジュールを設定できません。"
    ),
    "Choose a day this IO still runs on.": "この広告掲載申込がこれから放映する日を選んでください。",
    "{ad} (older version)": "{ad}（以前のバージョン）",
    "The owner isn't taking changes now, so the schedule stays as it is.": (
        "オーナーが現在変更を受け付けていないため、放映スケジュールは変更できません。"
    ),
    "The owner stopped {ad}.": "「{ad}」はオーナーが止めたため設定できません。",
    "{ad} is longer than the usual ad ({s} s).": (
        "「{ad}」は通常放映の広告（{s}秒）より長いため設定できません。"
    ),
    "{ad} uses values this IO doesn't have: {names}.": (
        "「{ad}」には、この広告掲載申込にない値（{names}）が使われています。"
    ),
    "No such IO.": "広告掲載申込が見つかりません。",
    "Only the operator can cancel a line.": "明細の取り消しは運営者だけができます。",
    "A booking can only end after its first day: cancel it instead.": (
        "予約は初日より後にしか終了できません。取り消してください。"
    ),
    "Give a reason.": "理由を入力してください。",
    "Back to the advertiser is 0 to 100 %.": "広告主への返金は0〜100%です。",
    "No running booking for this line.": "この明細には実行中の予約がありません。",
    "Only the operator can decide a review.": "確認中の日の判断は運営者だけができます。",
    "This day is already decided.": "この日はすでに確定しています。",
    "This day isn't under review.": "この日は確認中ではありません。",
    "Cancel from today or a later day of the line.": "今日以降の日から取り消してください。",
    "This booking came from an IO: cancel it on the operator's IOs page.": "この予約は広告掲載申込から作られました。運営者の広告掲載申込ページで取り消してください。",  # noqa: E501
    "{slot} isn't for sale any more (line {n}).": "{slot} は販売停止中です（明細{n}）。",
    "{slot} has no screens paired (line {n}).": (
        "{slot} にはペアリングされたスクリーンがありません（明細{n}）。"
    ),
    "{slot} has no verified website (line {n}).": (
        "{slot} には確認済みのウェブサイトがありません（明細{n}）。"
    ),
    "{slot} has {have} of {need} screens paired (line {n}). Pair them, then accept.": (
        "{slot} のペアリングされたスクリーンは {need} 台中 {have} 台です（明細{n}）。"
        "ペアリングしてから承認してください。"
    ),
    "{n} screens": "{n} 台",
    "Give the IO a name.": "広告掲載申込に名前をつけてください。",
    "The first day must be after today (line {n}).": "開始日は明日以降にしてください（明細{n}）。",
    "Give a value for exactly: {names}.": "次の値をすべて入力してください：{names}。",
    "A value is at most {max} characters.": "値は{max}文字までです。",
    "This IO is no longer waiting for an answer.": "この広告掲載申込はもう承認待ちではありません。",
    "Card payments aren't set up here.": (
        "カード払いが設定されていません。"
    ),
    "Add a card on Wallet first.": "先にウォレットでカードを登録してください。",
    "{owner} can't take payments yet.": "{owner}はまだ支払いを受け付けられません。",
    "The owner changed a price since you added it. Check the new total and send again.": "追加した後にオーナーが料金を変えました。新しい合計を確かめて、もう一度送信してください。",  # noqa: E501
    "Your card was declined. Change it on Wallet and send again.": (
        "カードが使えませんでした。ウォレットでカードを変更して、もう一度送信してください。"
    ),
    "This IO is no longer open.": "この広告掲載申込はもう有効ではありません。",
    "Accept": "承認する",
    "Decline": "却下する",
    "Nothing else is waiting.": "ほかに待っているものはありません。",
    "Fill in {name} to accept.": "承認するには {name} を入力してください。",
    "{name} is at most {max} characters.": "{name} は{max}文字までです。",
    "No room in {slot} · {name} on {day} (line {n}).": (
        "{slot} · {name} の {day} は満枠です（明細{n}）。"
    ),
    "Choose a kind.": "時間帯を選んでください。",
    "{name} doesn't run on those days.": "{name} はその期間に放映がありません。",
    "{name} isn't on sale.": "{name} は販売していません。",
    "See the calendar": "カレンダーを見る",
    "Open on {days}": "{days}に空き",
    "full on {days}": "{days}は満枠",
    "; ": "、",
    "{a}–{b}": "{a}–{b}時",
    ", ": "・",
    "{wd} {m}/{d}": "{m}/{d}（{wd}）",
    "{m}/{y}": "{y}年{m}月",
    "1 screen": "1 台",
    "Coupon and survey": "クーポン・アンケート",
    "{amount}/day": "{amount}/日",
    "{amount}/week": "{amount}/週",
    "{amount}/month": "{amount}/月",
    "{first} – {last}": "{first} 〜 {last}",
    "{h} h": "{h}時間",
    "{h} h in total": "計{h}時間",
    "{name} is full on {days}.": "{name} は {days} が満枠です。",
    "Full on {days}": "{days} は満枠",
    "At least {n} plays an hour": "1時間に最低{n}回",
    "{n} on average": "実績 平均{n}回",
    "How often": "流れる回数",
    "Mon": "月",
    "Tue": "火",
    "Wed": "水",
    "Thu": "木",
    "Fri": "金",
    "Sat": "土",
    "Sun": "日",
    # the shop's timetable
    "Sales timetable": "販売の時間割",
    "Pick a kind and drag across the hours to paint it. Unpainted hours play your Programme.": (
        "時間帯を選び、時間をなぞって塗ります。塗っていない時間は番組表が流れます。"
    ),
    "For sale": "販売中",
    "Not on sale": "販売停止中",
    "{price}/day": "{price}／日",
    "{price}/week": "{price}／週",
    "{price}/month": "{price}／月",
    "1 advertiser": "1広告主のみ",
    "Up to {n} advertisers": "最大{n}広告主",
    "Advertisers not set": "広告主の数が未設定",
    "Edit": "編集",
    "Reopen": "販売を再開",
    "Stop selling": "販売を停止",
    "+ New kind": "＋ 時間帯を作る",
    "Colour": "色",
    "Copy to my other slots": "ほかの配信面にコピー",
    "Copied to {n} slots.": "{n}面にコピーしました。",
    "{n} slots were not copied: they have sales still to come.": (
        "{n}面は販売予定があるためコピーしませんでした。"
    ),
    "A kind needs a name.": "時間帯には名前が必要です。",
    "Not a colour.": "色が正しくありません。",
    "No such kind.": "その時間帯はありません。",
    "There is already a kind called {name}.": "{name} という時間帯はすでにあります。",
    "A slot has at most 8 kinds.": "時間帯は1つの配信面に8つまでです。",
    "A slot needs at least one kind.": "配信面には時間帯が1つ以上必要です。",
    "{name} is sold until {day}: it can't be removed.": (
        "{name} は {day} まで販売済みのため、削除できません。"
    ),
    "{name} is sold until {day}: its ads can't play less often.": (
        "{name} は {day} まで販売済みのため、広告が流れる回数を減らせません。"
    ),
    "{name} is sold until {day}: its advertisers can't go down.": (
        "{name} は {day} まで販売済みのため、広告主の数を減らせません。"
    ),
    "Give the advertiser a reason.": "広告主に理由を伝えてください。",
    "This IO can't be withdrawn now.": "この広告掲載申込は今は取り下げられません。",
    "A coupon code is 1 to 16 capital letters, digits and hyphens, not {code}.": (
        "クーポンコードは英大文字・数字・ハイフンの1〜16文字です：{code}"
    ),
    "A booking is a survey or an offer, not both.": "予約はアンケートか特典のどちらか一方です。",
    "A survey in an owner's slot needs an offer: the coupon is the reward for answering.": "オーナーの配信面のアンケートには特典が必要です。クーポンが回答のお礼になります。",  # noqa: E501
    "A survey needs a question card in the creative.": "アンケートには広告に質問カードが必要です。",
    "A survey needs a QR code in the creative that links somewhere.": (
        "アンケートには、リンク先のあるQRコードが広告に必要です。"
    ),
    "No such creative: {sha}.": "その素材は見つかりません：{sha}。",
    "An offer needs a title.": "特典にはクーポン名が必要です。",
    "A coupon is valid for 1 to 365 days, not {days}.": (
        "クーポンの有効日数は1〜365日です：{days}日。"
    ),
    "A coupon needs the owner's member integration.": "クーポンにはオーナーの会員連携が必要です。",
    "Add": "追加",
    "Sites": "ウェブサイト",
    "Website": "ウェブサイト",
    "Refused": "拒否されたウェブサイト",
    "Add and verify": "追加して確認",
    "This slot plays nowhere until a site is ticked and verified.": "確認済みのウェブサイトにチェックを入れるまで、この配信面はどこにも表示されません。",  # noqa: E501
    "not verified": "未確認",
    "{n} times": "{n} 回",
    "Changes to sites": "ウェブサイトの変更",
    "Site added": "ウェブサイトを追加",
    "Site verified": "ウェブサイトを確認",
    "Site deleted": "ウェブサイトを削除",
    "Ticked": "配信面に追加",
    "Unticked": "配信面から外す",
    "Verify": "確認する",
    "Verified {date}": "{date}に確認済み",
    "Not verified": "未確認",
    "Test site": "テスト用",
    "Checking…": "確認中…",
    "Put this in {url}": "{url} に次の内容を置いてください",
    "or add a DNS TXT record": "または DNS の TXT レコードを追加",
    "That file or record holds another site's value.": "そのファイルまたはレコードには別のウェブサイトの値があります。",  # noqa: E501
    "Nothing found at {url} or {name}.": "{url} にも {name} にも見つかりません。",
    "Couldn't reach {host}. Try again in a while.": "{host} に接続できません。しばらくしてからもう一度お試しください。",  # noqa: E501
    "Back to the advertiser (%)": "広告主への返金 (%)",
    "Wallet": "ウォレット",
    "Earnings": "売上・入金",
    "Held for IOs": "確保中",
    "Card": "カード",
    "none yet": "未登録",
    "Add a card": "カードを登録",
    "Change card": "カードを変更",
    "Card not saved": "カードは登録されていません",
    "Couldn't reach Stripe. Try again.": "Stripe に接続できませんでした。もう一度お試しください。",
    "Stripe didn't save a card.": "Stripe でカードが保存されませんでした。",
    "This card page has been used or isn't yours.": (
        "このカード登録ページは使用済みか、別の組織のものです。"
    ),
    "Stripe": "Stripe",
    "Stripe: ready": "Stripe：利用可能",
    "Open Stripe": "Stripe を開く",
    "Stripe: set it up to be paid": "Stripe：入金を受けるには設定が必要です",
    "Set up Stripe": "Stripe を設定",
    "Continue on Stripe": "Stripe で続ける",
    "Set up Stripe to sell": "販売のため Stripe を設定",
    "History": "履歴",
    "Still to air": "放映待ち",
    "Being checked": "確認中",
    "Transfer received": "入金済み",
    "Transfers": "振込",
    "To air": "放映待ち",
    "Settled": "精算済み",
    "Each day": "日ごとの内訳",
    "Status by day": "日ごとの状態",
    "Nothing accepted yet.": "承認した広告掲載申込はまだありません。",
    "Last transfer {day}": "最後の振込 {day}",
    "{n} days settled": "{n}日精算済み",
    "1 day settled": "1日精算済み",
    "1 day being checked": "確認中 1日",
    "1 day to air": "放映待ち 1日",
    "{n} partly refunded": "{n}日一部返金",
    "{settled} ({part})": "{settled}（{part}）",
    "{n} days being checked": "確認中 {n}日",
    "{n} days to air": "放映待ち {n}日",
    "Partly refunded {pct}%": "一部返金 {pct}%",
    "Stripe pays your settled earnings to your bank; Stripe's card fees come out first.": (
        "確定した売上は Stripe があなたの口座へ振り込みます。"
        "Stripe の決済手数料が先に差し引かれます。"
    ),
    "Next 30 days": "今後30日",
    "Screen count": "スクリーン数",
    "Fee": "手数料",
    "Cancel from": "取り消す日",
    "Dates": "日付",
    "Fee (%)": "手数料（%）",
    "Held for an IO": "確保",
    "IO": "広告掲載申込",
    "Kind": "時間帯",
    "Money": "お金",
    "Offer deadline (hours)": "回答期限（時間）",
    "Days settled": "精算済みの日数",
    "Running or not started": "実施中・開始前",
    "Cancelled lines": "取り消し済み",
    "Cancelled by": "取消者",
    "Cancelled on": "取消日",
    "Refund to the advertiser": "広告主への返金",
    "Nothing is running or coming up.": "実施中・予定の広告掲載申込はありません。",
    "Nothing has ended.": "終了した広告掲載申込はありません。",
    "No line has been cancelled.": "取り消された明細はありません。",
    "Confirmed after review": "確認後に確定",
    "Confirm": "確定",
    "Back": "戻る",
    "Confirm the cancellation": "取消の確認",
    "Refund": "返金",
    "Settings": "設定",
    "Under-delivered days": "配信不足の日",
    "Delivery = share of the bought time on air × share of loops that played the ad to the end."
    " The suggested refund leaves out loops lost to the advertiser's own file errors.": (
        "配信率 = 放映時間の割合 × 最後まで再生したループの割合。"
        "返金の初期値は、広告主のファイルエラーで逃したループを除いて計算しています。"
    ),
    "Time": "日時",
    "Enter whole numbers for the fee and the deadline.": "手数料と期限は整数で入力してください。",
    "On air / bought (hours)": "放映／購入（時間）",
    "Loops": "ループ",
    "Plays": "再生",
    "File errors": "ファイルエラー",
    "Playback errors": "再生エラー",
    "Delivered (%)": "配信率（%）",
    "No measurement": "計測なし",
    "Back to the advertiser": "広告主へ",
    "paid to the owner": "オーナーへ",
    "Confirm refund": "返金を確定",
    "No days are waiting for a decision.": "配信不足の日はありません。",
    "Enter a whole percentage.": "整数の割合を入力してください。",
    "Enter a date and a whole percentage.": "日付と整数の割合を入力してください。",
    # the operator cancels a line
    "Cancel this line": "この明細を取り消す",
    "Cancel {what}": "{what} を取り消す",
    "Review the cancellation": "取り消しの内容を確認",
    "The advertiser and the owner will see this reason.": "この理由は広告主とオーナーに表示されます。",  # noqa: E501
    "Ended": "終了",
    "Cancel {slot} · {kind} on {io} from {date}.": (
        "{io} の {slot} · {kind} を {date} から取り消します。"
    ),
    "Cancel {slot} · {kind} on {io} from {date}: {days}.": (
        "{io} の {slot} · {kind} を {date} から取り消します：{days}。"
    ),
    "{amount} back to {advertiser}": "{advertiser} へ {amount} を返金",
    "{amount} to {owner}": "{owner} へ {amount}",
    "Fee {amount}": "手数料 {amount}",
    "Reason: {reason}": "理由: {reason}",
    "Cancelled {slot} on {io} from {date}.": "{io} の {slot} を {date} から取り消しました。",
    "Cancelled {slot} on {io} from {date}. {back} back to {advertiser}, {amount} to {owner}.": (
        "{io} の {slot} を {date} から取り消しました。"
        "{advertiser} へ {back} を返金、{owner} へ {amount}。"
    ),
    # reports
    "Report": "レポート",
    "Ad": "広告",
    "Answers": "回答",
    "Choice": "選択肢",
    "Question": "質問",
    "Rate": "回答率",
    "Days": "日数",
    "Views": "表示回数",
    "Scans": "スキャン数",
    "Coupons used": "クーポン利用数",
    "Till amount": "レジ金額",
    "Earned": "受取済み",
    "Expected": "放映待ち",
    # slot tabs, sales
    "Sell": "販売",
    "Sections of this slot": "この配信面のページ",
    "Sales, next 30 days": "今後30日の販売",
    "{sold} / {total} position-days": "{sold} / {total}（広告主×日）",
    "Waiting for your answer": "承認待ち",
    "Needs your answer": "回答が必要",
    "{n} waiting": "{n}件",
    "{n} days left": "あと{n}日",
    "Not for sale": "販売なし",
    "{n} contending": "競合{n}件",
    "{day} {kind}: {sold} of {positions} sold, {pending} waiting": (
        "{day} {kind}：{positions}広告主中{sold}広告主販売済み、{pending}広告主承認待ち"
    ),
    "{day} {kind}: {state}": "{day} {kind}：{state}",
    "{m}/{d} ({wd})": "{m}/{d}（{wd}）",
    "{d} ({wd})": "{d}（{wd}）",
    "Sold (accepted)": "販売済み（承認）",
    "Free": "空き",
    "Sales by kind and day": "時間帯ごと・日ごとの販売状況",
    "Orders": "広告掲載申込",
    "Edits don't reach days already sold.": "変更は販売済みの日には反映されません。",
    "Nothing sold or waiting in the next 30 days.": "今後30日に販売済み・承認待ちはありません。",
    "This slot's kinds and sales timetable will replace those of:": (
        "この配信面の時間帯と販売の時間割で、次の配信面を置き換えます："
    ),
    "Left as they are, because a kind is on sale:": (
        "販売中の時間帯があるため、次の配信面はそのままです："
    ),
    "You have no other slots.": "ほかの配信面はありません。",
    "Copy these kinds and timetable to my other slots": "この時間帯と時間割をほかの配信面にコピー",
    "Earnings by day": "日ごとの売上",
    "Waiting": "待機中",
    "Released to the advertiser": "広告主へ返金済み",
    "Download lines (CSV)": "明細をダウンロード（CSV）",
    "Download answers (CSV)": "回答をダウンロード（CSV）",
    "Download IOs (CSV)": "広告掲載申込をダウンロード（CSV）",
    "Download days (CSV)": "日ごとの売上をダウンロード（CSV）",
    "Scanning members": "会員数",
    "Coupon use by choice shows from {day}, when no coupon can still be used": (
        "選択肢ごとのクーポン利用は、{day} 以降、利用できるクーポンがなくなってから表示されます"
    ),
    "Coupon use by choice shows from {k} coupon users per choice": (
        "選択肢ごとのクーポン利用は、選択肢ごとのクーポン利用者が{k}人以上になると表示されます"
    ),
    "cancelled": "取消済み",
    "ended": "終了",
    "running": "掲載中",
    # delivery on the reports
    "Delivery": "配信実績",
    "Screens delivering": "配信したスクリーン",
    "Under review": "確認中",
    "{n} plays arrived after the day was settled": "{n}件の再生が精算後に届きました",
    "Hours with traffic: {n} of {m}": "表示があった時間: {m}時間中{n}時間",
    "Views outside bought hours: {n}": "購入した時間外の表示回数: {n}",
    "Views by bought hour": "購入した時間ごとの表示回数",
    "Hour": "時刻",
    "2-second views": "2秒表示回数",
    "First-frame impressions": "初回フレーム表示回数",
    "No views": "表示なし",
    "Hours on air": "放映時間",
    "Refused events": "拒否されたイベント",
    "Malformed": "不正な形式",
    "Too old": "古すぎる",
    "Not booked that day": "その日の予約なし",
    "Outside its hours": "時間帯の外",
    "Another screen's play or loop": "別のスクリーンの再生またはループ",
    "Position not moving": "再生位置が進まない",
    "Decision": "回答",
    "1 day left": "あと1日",
    "{n} hours left": "あと{n}時間",
    "1 hour left": "あと1時間",
    "Under 1 hour left": "あと1時間未満",
    "After that it is cancelled automatically and the advertiser is refunded.": "過ぎると自動で取り消され、広告主に返金されます。",  # noqa: E501
    "You receive": "受取額",
    "Total {total} − fee {pct}%": "総額 {total} − 手数料 {pct}%",
    "Paid the day after each day airs. Screens pay automatically at 95% delivery or more; days below that are checked by the operator.": "放映した日ごとに翌日精算。スクリーンは配信95%以上で自動、満たない日は運営者が確認します。",  # noqa: E501
    "Sells 1 position of {kind} on {slot}, {first} – {last}: {days}, {hours}.": "{slot} の {kind} を1広告主分、{first}〜{last}（{days}、{hours}）で販売します。",  # noqa: E501
    "This IO": "この広告掲載申込",
    "Sold to others": "他に販売済み",
    "SOLD": "完売",
    "Sold out": "満枠",
    "Already sold out on {days}.": "{days} は他で売り切れのため、承認できません。",
    "This IO takes 1 of {positions} positions. Full on {days} then.": "{positions}広告主分のうちこの広告掲載申込で1広告主分。承認すると {days} は満枠になります。",  # noqa: E501
    "This IO takes 1 of {positions} positions. {n} stay free.": "{positions}広告主分のうちこの広告掲載申込で1広告主分。残り{n}広告主分は空きです。",  # noqa: E501
    "Accepting this fills {days}. Pending {number} can no longer be accepted for that day.": "承認すると {days} は満枠になり、承認待ちの {number} はその日を承認できなくなります。",  # noqa: E501
    "The ad, as it will play": "放映される広告のプレビュー",
    "Advertiser's suggestion: {value}": "広告主の案: {value}",
    "{m}/{d}": "{m}/{d}",
    # the deal page: an IO once sent, for both sides
    "Accepted ✓": "承認済み",
    "On air ✓": "放映済み",
    "On air: now": "放映：放映中",
    "On air: scheduled": "放映：予定",
    "Settled ✓": "精算済み",
    "Settlement": "精算",
    "Settlement: in progress": "精算：精算中",
    "Settlement: under review": "精算：確認中",
    "Waiting for an answer": "承認待ち",
    "Waiting for {owner} to answer. Deadline {when}.": (
        "{owner}の回答を待っています。期限 {when}。"
    ),
    "Withdrawn on {day}.": "{day}に取り下げました。",
    "The hold of {amount} on your card was released.": "カードの{amount}の確保を解除しました。",
    "{owner} declined: {reason}.": "{owner}が却下しました：{reason}。",
    "{owner} declined.": "{owner}が却下しました。",
    "Cancelled: no answer came in time.": "期限までに回答がなかったため取り消されました。",
    "{k} of {n} lines are still to air.": "{n}件の明細のうち{k}件が放映予定です。",
    "{k} of {n} lines are on air.": "{n}件の明細のうち{k}件が放映中です。",
    "{k} of {n} lines are being settled.": "{n}件の明細のうち{k}件が精算中です。",
    "{k} of {n} lines are under review.": "{n}件の明細のうち{k}件が確認中です。",
    "1 of {n} lines is still to air.": "{n}件の明細のうち1件が放映予定です。",
    "1 of {n} lines is on air.": "{n}件の明細のうち1件が放映中です。",
    "1 of {n} lines is being settled.": "{n}件の明細のうち1件が精算中です。",
    "1 of {n} lines is under review.": "{n}件の明細のうち1件が確認中です。",
    "On air from {day}.": "{day}から放映します。",
    "On air ({first}–{last}, day {n}).": "放映中です（{first}〜{last}、{n}日目）。",
    "Aired on {day}.": "{day}に放映しました。",
    "Aired on {first} – {last}.": "{first}〜{last}に放映しました。",
    "After that it is cancelled automatically.": "過ぎると自動で取り消されます。",
    "Settling.": "精算中です。",
    "Settled.": "精算しました。",
    "Refunded {amount}.": "返金 {amount}。",
    "Delivery was {pct}%, so the operator is checking it.": "配信率が{pct}%のため、運営者が確認しています。",  # noqa: E501
    "{n} days delivered under 95%, so the operator is checking them.": "配信率が95%に届かない日が{n}日あるため、運営者が確認しています。",  # noqa: E501
    "The operator is checking delivery.": "運営者が配信を確認しています。",
    "Delivery rate {pct}%.": "配信率 {pct}%。",
    "Delivered in full on {ok} of {n} days.": "配信 {ok}/{n}日。",
    "1 page view.": "表示 1回。",
    "{n} page views.": "表示 {n}回。",
    "Refund due {amount}": "返金予定 {amount}",
    "1 QR scan": "スキャン1件",
    "{n} QR scans": "スキャン{n}件",
    "{list}.": "{list}。",
    "What you bought": "購入内容",
    "What you sold": "販売内容",
    "Measured only for the 1 hour after acceptance at {time}": (
        "計測は承認時刻（{time}）以降の1時間"
    ),
    "Measured only for the {n} hours after acceptance at {time}": (
        "計測は承認時刻（{time}）以降の{n}時間"
    ),
    "Not measured: before acceptance": "承認前のため計測なし",
    "{day}: {text}": "{day}：{text}",
    "Cancelled by the operator from {date} (reason: {reason})": "運営者が {date} から取り消しました（理由: {reason}）",  # noqa: E501
    "Ended early, from {date}.": "{date}から掲載を終了しました。",
    "Waiting for the owner's answer": "オーナーの承認待ち",
    "What was booked": "予約内容",
    "{amount} went back to {advertiser}.": "{amount} を{advertiser}に返金しました。",
    "{owner} received {amount}.": "{owner} は {amount} を受け取りました。",
    "Results": "結果",
    "Delivery rate": "配信率",
    "Delivered": "配信",
    "{ok} of {n} days": "{ok}/{n}日",
    "1 day under review": "確認中 1日",
    "{n} days under review": "確認中 {n}日",
    "Page views": "表示",
    "{n} ({k} of {m} bought hours)": "{n}回（購入時間 {m}時間中{k}時間）",
    "QR scans": "スキャン",
    "1 scan": "1件",
    "{n} scans": "{n}件",
    "Coupon uses": "クーポン利用",
    "1 use": "1件",
    "{n} uses": "{n}件",
    "— (not on air yet)": "—（放映前）",
    "— (not measured yet)": "—（まだ計測なし）",
    "— (no coupon use)": "—（クーポン利用0）",
    "— (no amounts reported)": "—（金額の報告なし）",
    "On hold": "確保中",
    "Held": "確保額",
    "Spent": "支払済み",
    "Refunded so far": "返金済み",
    "Hold released": "確保の解除",
    "Refund due": "返金予定",
    "1 IO": "1件",
    "{n} IOs": "{n}件",
    "of which refund due {amount}": "うち返金予定 {amount}",
    "Refund known after the check": "返金額は確認後",
    "(confirmed after review)": "（確認後に確定）",
    "Delivery by day": "日ごとの配信",
    "Download CSV": "CSVをダウンロード",
    # the deal page, the owner's view
    "Answer by {when} ({left})": "回答期限 {when}（{left}）",
    "{advertiser} withdrew it on {day}.": "{advertiser}が{day}に取り下げました。",
    "Declined on {day}: {reason}": "{day}に却下しました：{reason}",
    "Declined on {day}.": "{day}に却下しました。",
    "Cancelled: you did not answer in time.": "期限までに回答しなかったため取り消されました。",
    "{amount} received; it is counted in Earnings.": (
        "受取額 {amount} は売上・入金に計上済みです。"
    ),
    "What you receive is confirmed after review.": "受取額は確認後に確定します。",
    "Received": "受取額",
    "To come": "放映待ち",
    "{day} {time}": "{day}{time}",
    "today ({day})": "今日（{day}）",
    "Today ({day}) has already started.": "今日（{day}）はすでに始まっています。",
    "{days} has already started.": "{days}はすでに始まっています。",
    "{days} have already started.": "{days}はすでに始まっています。",
    "If you accept, today's delivery is measured from the time you accept (1 hour left).": (
        "承認すると、今日の配信は承認した時刻から計測されます（残り1時間）。"
    ),
    "If you accept, today's delivery is measured from the time you accept ({n} hours left).": (
        "承認すると、今日の配信は承認した時刻から計測されます（残り{n}時間）。"
    ),
    "Delivery on {days} is not measured, even if you accept.": (
        "承認しても、{days}の配信は計測されません。"
    ),
}


def t(text: str, locale: str) -> str:
    return JA.get(text, text) if locale == "ja" else text


class TemplateError(ValueError):
    """A user-facing error: an English template and its values, so a page can translate it.
    `str(e)` is the English message."""

    def __init__(self, template: str, **params: object) -> None:
        # without values it is the message as written: braces in it (a repr, a parser's words) stay
        super().__init__(template.format(**params) if params else template)
        self.template = template
        self.params = params

    def translated(self, locale: str) -> str:
        # text values (a kind, "(nothing)") are translated too; a name has no entry and stays
        if not self.params:
            return t(self.template, locale)
        return t(self.template, locale).format(
            **{k: t(v, locale) if isinstance(v, str) else v for k, v in self.params.items()}
        )


def pick_locale(cookie: str | None, accept_language: str | None) -> Literal["ja", "en"]:
    """The `lang` cookie, else the first of ja/en in Accept-Language (order, not q), else ja."""
    if cookie == "ja" or cookie == "en":
        return cookie
    for part in (accept_language or "").split(","):
        lang = part.split(";")[0].strip().lower().split("-")[0]
        if lang == "ja" or lang == "en":
            return lang
    return "ja"
