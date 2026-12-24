// <message-preview kind full by at>text</message-preview>: a message as a TV will show it (スクリーンメッセージ's confirm step).
import type { Bulletin } from './screen/messages';
import { drawBulletins, FULL, STRIP } from './screen/bulletin';

customElements.define('message-preview', class extends HTMLElement {
  connectedCallback() {
    const get = (n: string) => this.getAttribute(n) ?? '', full = this.hasAttribute('full');
    const box = document.createElement('div');
    box.className = full ? 'bulletins' : 'bulletins low';
    const text = this.textContent ?? '';
    this.replaceChildren(box);
    drawBulletins(box, [{ kind: get('kind') as Bulletin['kind'], text, by: get('by'), at: get('at') }], full ? FULL : STRIP, 'cqmin');
  }
});
