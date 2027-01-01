# Promoreel

[English](README.md) | 日本語

自分のスクリーンやWebページの広告枠を販売できます。Promoreel は、自分のサーバーで動かす、インタラクティブな動画広告のマーケットプレイスです。スクリーンのオーナーが時間帯と料金を決め、広告主がオンラインで予約し、広告は各スクリーンのブラウザーで流れます。

![広告主の予約ページ（英語表示）：スクリーンごとの時間帯、広告が流れる回数、1か月の料金](docs/images/book.png)

- **オーナー**は、スクリーンの1週間を時間帯に分けてそれぞれに料金を付け、届いた広告掲載申込を承認または却下します。売れていない時間には、自分の動画、お知らせ、ニュース、天気を流せます。
- **広告主**は、内蔵の [Cuelay](https://github.com/promovolve/cuelay) エディターで、テキスト、QRコード、質問を重ねた動画広告を作り、月・週・日の単位で予約します。再生回数、スキャン数、質問への回答、クーポン利用数を確かめられます。
- **運営者**（あなた）は、組織と配信面を承認し、手数料を決め、放映が足りなかった日を確認します。
- **支払い**は、あなた自身の Stripe Connect アカウントで処理します。広告掲載申込を送った時点でカードに金額を確保し、オーナーが承認すると請求します。放映した内容はスクリーンが報告します。配信率が95%以上の日は自動で精算され、95%に満たない日は運営者が確認して返金を確定します。
- **スクリーンの前にいる人**は匿名のままです。オーナーの会員アプリは、会員が誰かを Promoreel に伝えずに、スキャンした会員へクーポンを渡せます。

![広告のエディター（英語表示）：動画に置いたQRコードを最初から最後まで表示。右の欄にリンク先、位置、表示時間、表示する場所](docs/images/editor.png)

ページは日本語と英語に対応しています。通貨はインストールごとに一つで、JPY、USD、EUR、GBP、KRW、CNY、TWD から選びます。

![オーナーの販売カレンダー（英語表示）：三つの時間帯と、日ごとの販売済みと空き](docs/images/slot.png)

**状況：** 開発の初期段階です。安定版やビルド済みのイメージはまだないため、ソースからビルドします。仕様は今後変わります。

## クイックスタート

[uv](https://docs.astral.sh/uv/)、Node 22 以降、Postgres 15 以降が必要です（Postgres は、下の手順では Docker で動かします）。

Promoreel と Cuelay を**同じフォルダーに並べて**クローンし、エディターとプレーヤーをビルドします。

```sh
git clone https://github.com/promovolve/promoreel.git
git clone https://github.com/promovolve/cuelay.git
npm --prefix cuelay ci
npm --prefix promoreel/design ci
npm --prefix promoreel/design run build
```

データベースとアプリを起動します。

```sh
docker run -d --name promoreel-db -p 127.0.0.1:5432:5432 \
  -e POSTGRES_PASSWORD=promoreel -e POSTGRES_DB=promoreel postgres:17

cd promoreel
export PROMOREEL_DATABASE_URL=postgresql://postgres:promoreel@localhost:5432/promoreel
export PROMOREEL_ORIGIN=http://localhost:8140
uv run uvicorn --factory promoreel.app:from_env --port 8140
```

Chrome で <http://localhost:8140> を開きます。最初のページで、セットアップコード（アプリの起動時にログに表示されます）、サイト名、メールアドレス、通貨、タイムゾーンを入力し、パスキーを作ります。通貨とタイムゾーンは後から変更できません。`127.0.0.1` ではなく `localhost` を使ってください。パスキーは IP アドレスでは使えません。

続けて、実際に何かを流してみます。

1. 右上の**オーナー**を押すと、**はじめに**が開きます。**スクリーン**を選び、設置場所を追加してから配信面を作ります。
2. 別のウィンドウで <http://localhost:8140/screen> を開くと、コードが表示されます。**はじめに**で**スマートフォンがなければ、テレビのコードをここで入力します**を押し、そのコードとスクリーンの名前を入力して**保存**を押します。
3. アカウントのメニュー（組織名またはメールアドレスのボタン）で**運営者に戻る**を選び、**配信面**で配信面を承認します。
4. もう一度**オーナー**を押します。**広告**で広告を作り、編集画面で**スクリーンに出す**を押して、配信面の**番組表**タブで追加します。

メニューの**ヘルプ**では、いまの立場（運営者、オーナー、広告主）で使う各ページを説明しています。

## 本番で動かす

| 設定 | |
| --- | --- |
| `PROMOREEL_DATABASE_URL` | 必須。マイグレーションは起動時に実行されます。 |
| `PROMOREEL_ORIGIN` | 必須。ブラウザーで開くアドレスです。`localhost` 以外では `https://…` にします。パスキーはこのホスト名に結び付くため、変更するとパスキーを作り直すことになります。 |
| `PROMOREEL_MEDIA_DIR` | アップロードされたファイルの保存先（既定は `media`）。R2 を設定した場合は使いません。 |
| `PROMOREEL_STRIPE_SECRET_KEY` | カード払いと入金を有効にします：[docs/payments.md](docs/payments.md)（英語）。設定しないと、広告主は有料の広告掲載申込を送れません。 |
| `PROMOREEL_R2_ACCOUNT_ID`、`_ACCESS_KEY_ID`、`_SECRET_ACCESS_KEY`、`_BUCKET`、`_PUBLIC_URL` | アップロードを Cloudflare R2 に保存します。五つすべてを設定するか、一つも設定しないかのどちらかです。 |
| `PROMOREEL_SCAN_ORIGIN` | スマートフォンがQRコードのリンクを開くアドレス。`PROMOREEL_ORIGIN` と違う場合に設定します。 |
| `PROMOREEL_SETUP_TOKEN` | 最初のページで入力するセットアップコード。設定しないとプロセスごとに別のコードを作ってログに出すため、複数のプロセスを動かすときは設定してください（Kubernetes では Secret `promoreel-setup` に入れます）。 |
| `PROMOREEL_ADDRESS_DATA` | 設置場所のフォームが住所を調べる先。[Geolonia 住所データ](https://github.com/geolonia/japanese-addresses-v2)のファイルを自分で配信する場合に、そのアドレス（`…/api/ja`、またはこのホストのパス）を設定します。設定しないと Geolonia の公開サーバーを使いますが、商用では自前の配信が推奨されています。 |

- **uvicorn のワーカーは一つにします。** サインインとスクリーンの接続をメモリーに持つためです。複数のプロセスを動かすには Kubernetes クラスターを使います。[deploy/k8s](deploy/k8s) は Docker Desktop 用の例で、[docs/k8s-trial.md](docs/k8s-trial.md)（英語）で説明しています。Pod どうしは相互 TLS で通信するため、最初のデプロイの前に `dev/cluster-tls.sh CONTEXT NAMESPACE` を一度実行します。
- **データベースには、そのデータベースを所有するロールで接続します。** スーパーユーザーは使いません。
- **リバースプロキシの後ろで動かすとき**は、`--proxy-headers --forwarded-allow-ips=PROXY_IP` を付けます。付けないと、すべての訪問者とスクリーンがプロキシのアドレスから来たように見え、サインインの回数制限と、スクリーンごとの許可アドレスが正しく働きません。
- **スクリーン**には、Chrome 系の新しいブラウザーが動く端末を使います。ストリーミングスティックや小型の PC などです。テレビ内蔵のブラウザーでは動きません。新しいバージョンをデプロイしたら、スクリーンを再読み込みしてください。
- **パスキーをなくしたとき**は、`uv run python -m promoreel link EMAIL` で新しいサインイン用リンクを表示します。運営者を増やすには `operator EMAIL` か、運営者自身の組織の画面の**運営者にする**を使います。

R2 のバケットには、次の三つのルールが必要です。

- CORS：`PROMOREEL_ORIGIN` からの、`Content-Type` ヘッダー付きの `PUT`
- CORS：すべてのオリジン（`*`）からの `GET` と `HEAD`
- ライフサイクル：`uploads/` 以下のオブジェクトを1日後に削除（アップロードされたファイルは、確認前にここへ置かれるため）

## ドキュメント

いずれも英語です。

- [全体のつながり](docs/architecture.md)：クラスター、その中のアクター、周りのサービス
- [オーナーの会員アプリをつなぐ](docs/owner-integration.md)：クーポン、アンケート、レジ
- [支払い](docs/payments.md)と、[Stripe のサンドボックスでの確認](docs/stripe-playbook.md)
- [広告が流れる順番](docs/ad-loop.md)：スクリーンが繰り返すループと、そのうちオーナーが使う分
- [QRコードのスキャンの行き先](docs/qr-scan-flows.md)
- [iPad をスクリーンとして使う](docs/ipad-screens.md)：必要な設定と、動画が止まったままのときの対処
- 組織が退会するときに[残すものと削除するもの](docs/data-retention.md)

## 開発

Python 3.12 を使います。テスト用データベースに使う `pgserver` パッケージに、それより新しいバージョン向けの wheel がないためです。

```sh
uv sync --extra dev
eval "$(dev/pg.sh)"          # .pg/ に使い捨ての Postgres を用意し、PROMOREEL_TEST_DATABASE_URL を設定
dev/check.sh                 # ruff、pyright、pytest
npm --prefix design test     # エディターのプラグイン、スクリーン、ウィジェット
npm --prefix design run typecheck
```

`dev/demo.sh --video ANY.mp4` は、サンプルデータの入ったマーケットを <http://localhost:8140> で起動します。オーナーの会員サイトの代わりになるものもポート 8142 で動き、立場ごとのサインイン用リンクが表示されます。`ffprobe` が必要です。Stripe のサンドボックスを設定すると、有料の広告掲載申込のサンプルも作られます。詳しくは `dev/demo.py` の冒頭をご覧ください。

**スマートフォンで試すとき**は、https と、スマートフォンから接続できるホスト名が必要です。Mac では [mkcert](https://github.com/FiloSottile/mkcert) を使い、次のようにします。`NAME` は `scutil --get LocalHostName` で表示される名前です。

```sh
mkcert -cert-file cert.pem -key-file key.pem NAME.local localhost
PROMOREEL_ORIGIN=https://NAME.local:8141 uv run uvicorn --factory promoreel.app:from_env \
  --host 0.0.0.0 --port 8141 --ssl-certfile cert.pem --ssl-keyfile key.pem
```

スマートフォンで mkcert のルート証明書（`mkcert -CAROOT` で表示されるフォルダーの `rootCA.pem`）を信頼する設定が必要です。

## ライセンス

Promoreel のライセンスは GNU Affero General Public License v3.0 のみ（AGPL-3.0-only、[LICENSE](LICENSE)）です。だれでも動かせますが、変更した Promoreel をネットワーク越しにほかの人へ提供する場合は、そのソースコードを利用者に提供しなければなりません。広告を作って再生する Cuelay は Apache-2.0 です。「Promoreel」という名前はライセンスの対象外で、フォークには別の名前を付けてください。この節は参考訳で、正式な条件は LICENSE の英文です。

設置場所の地図は、国土地理院の地理院タイルを読み込みます。同梱しているブラウザ用ライブラリのライセンスは `/static/design/licenses.md` にあります。

設置場所の検索で使う駅の一覧（`src/promoreel/static/stations.json`）は、「国土数値情報（鉄道データ）」（国土交通省、2025年度版、CC BY 4.0、<https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2025.html>）を `dev/stations.py` で加工して作成したものです。
