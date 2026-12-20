// A link as a QR, for a phone to scan: each [data-qr] on the page (the パスキー page's one-time link).
import { renderQr } from '../../../cuelay/src/qr/draw';

for (const box of document.querySelectorAll<HTMLElement>('[data-qr]')) {
  renderQr(box, box.dataset.qr, '#000000', '#ffffff', box.dataset.name ?? '');
}
