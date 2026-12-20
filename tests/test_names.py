"""The roles are advertiser, owner, venue and member: no brand, retailer, store or shopper
left in a name. Old migrations keep the old names; docs/superpowers and docs/reviews are history."""

# ruff: noqa: E501  (the allow lists are whole lines, as the guard reads them)
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent
SKIP = (
    "src/promoreel/migrations/", "docs/superpowers/", "docs/reviews/",
    "docs/payments.md", "docs/qr-scan-flows.md",
)  # fmt: skip

# a card's network, Promoreel's own logo, and a creative's brand (Cuelay's words)
ALLOWED_BRAND = [
    "design/src/host.ts: const FIRST_WORDS = new Set(['Text', 'Your message here', 'Have you heard of this brand?'].flatMap(k => [k, JA[k] ?? k]));",
    "design/src/ja.ts: 'Have you heard of this brand?': 'このブランドをご存じですか？',",
    "design/src/ja.ts: 'Add a question: a brand-lift card the viewer answers': '質問を追加: 視聴者が答えるブランドリフトのカード',",
    "docs/stripe-playbook.md: - Wallet shows the card's brand and last 4 digits.",
    "src/promoreel/payments.py: what it shows (the card's brand and last 4 digits).",
    'src/promoreel/payments.py: brand: str  # "visa", "jcb", …',
    "src/promoreel/payments.py: return str(pm.id), Card(str(pm.card.brand), str(pm.card.last4))",
    "src/promoreel/payments.py: return str(pm.id), Card(str(pm.card.brand), str(pm.card.last4))",
    'src/promoreel/payments.py: "select card_brand, last4 from advertiser_cards"',
    'src/promoreel/payments.py: "update advertiser_cards set payment_method = %s, card_brand = %s, last4 = %s,"',
    "src/promoreel/payments.py: (payment_method, c.brand, c.last4, by, org_id, session_id),",
    "src/promoreel/static/app.css: .brand { font-size: 1.15em; font-weight: 700; color: var(--fg); text-decoration: none; }",
    "src/promoreel/static/app.css: .brand img { display: block; height: 1.75rem; width: auto; max-width: 12rem; object-fit: contain; }",
    'src/promoreel/templates/base.html: <a class="brand" href="{{ home }}">{% if logo %}<img src="{{ media_url(logo) }}" alt="{{ site }}">{% else %}{{ site }}{% endif %}</a>',
    'src/promoreel/templates/base.html: <a class="brand"{% if not phone %} href="{{ home }}"{% endif %}>{% if logo %}<img src="{{ media_url(logo) }}" alt="{{ site }}">{% else %}{{ site }}{% endif %}</a>',
    "src/promoreel/templates/design.html: .design-bar .brand { font-weight: 700; text-decoration: none; }",
    "src/promoreel/templates/design.html: .design-bar .brand img { display: block; height: 1.5rem; width: auto; max-width: 10rem; }",
    'src/promoreel/templates/design.html: <a class="brand" href="{{ home }}">{% if logo %}<img src="{{ media_url(logo) }}" alt="{{ site }}">{% else %}{{ site }}{% endif %}</a>',
    'src/promoreel/templates/io.html: {% if card %}<p>{{ t("Sending holds {amount} on your card {card} until {owner} answers. If they decline, or don\'t answer in time, the hold is released.").format(amount=total|money, card=card.brand|upper ~ " ••••" ~ card.last4, owner=owner) }}</p>',
    'src/promoreel/templates/wallet.html: <p>{{ t("Card") }}: {{ card.brand|upper ~ " ••••" ~ card.last4 if card else t("none yet") }}',
]  # fmt: skip
# "stores", the verb: saving things
ALLOWED_STORE = [
    "docs/data-retention.md: **Stored files.** Promoreel stores each uploaded file once, by its hash, and two organisations",
    "docs/owner-integration.md: per member, and Promoreel stores only a hash of it per booking.",
    'src/promoreel/__main__.py: b.add_argument("--survey", action="store_true", help="its QR code opens the ad\'s survey")',
    "src/promoreel/ads.py: from promoreel import assets as asset_store",
    "src/promoreel/ads.py: await asset_store.hold(conn, shared=True)",
    "src/promoreel/ads.py: ([h for h in assets.values() if asset_store.SHA256.fullmatch(h)],),",
    "src/promoreel/ads.py: return path if await asset_store.registered(conn, sha, ext) else None",
    'src/promoreel/ads.py: if ext not in asset_store.EXTS or f"{sha}.{ext}" not in uploaded:',
    "src/promoreel/creatives.py: video, click, params = _read_vast(vast_xml, names[1])  # first: a bad tag stores no files",
    "src/promoreel/scans.py: stores the link and the time, nothing about the phone or the member; an owner's claim adds its",
    "src/promoreel/scans.py: is the owner's opaque token, the same for one member on every scan; Promoreel stores only",
    "src/promoreel/survey.py: booking, \"answered\", tells this browser's later scans to thank rather than ask; Promoreel stores",
    'src/promoreel/survey.py: no questions left: the page thanks, a post stores nothing."""',
]  # fmt: skip


def hits(pattern: str) -> list[str]:
    """Each line matching, as "path: text": no line number, so an edit above it doesn't move it."""
    files = subprocess.run(
        ["git", "ls-files", "src/promoreel", "design/src", "dev", "deploy", "docs"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    found = list[str]()
    for name in files:
        if name.startswith(SKIP) or not (ROOT / name).is_file():
            continue
        try:
            lines = (ROOT / name).read_text().splitlines()
        except UnicodeDecodeError:
            continue  # an image or a font
        found += [f"{name}: {line.strip()}" for line in lines if re.search(pattern, line)]
    return found


def test_no_retail_words_are_left() -> None:
    assert hits(r"(?i)retailer|shopper") == []
    assert hits(r"\bbrand(s|_\w+)?\b|\w+_brand\b") == ALLOWED_BRAND
    assert hits(r"\bstores?_\w+|\w+_stores?\b|STORE_\w+|\bstores\b") == ALLOWED_STORE
    # `store` as a name ({{ store.name }}, store=…, store: Venue); saving reads store.get(), app.store
    assert hits(r"(?<![\w.'\"/-])store\b(?=\.(?!get\b|set\b)\w|=|\s*[,)]|: [A-Z])") == []
