// Draws messages in their designs: templates/bulletin.html's <template>s, filled. The TV's and its preview's.
import type { Bulletin } from './messages';

export const FULL = 13.5, STRIP = 7; // the largest a first line gets, in % of the screen's shorter side

/** Fills `el` with `bulletins`, each as large as its text fits: from `most` down, in `unit`s of the screen. */
export function drawBulletins(el: HTMLElement, bulletins: Bulletin[], most: number, unit = 'vmin'): void {
  const key = JSON.stringify(bulletins.map(({ kind, text, by, at }) => [kind, text, by, at]));
  if (el.dataset.key !== key) { // the same is left alone, so it isn't read out again
    el.dataset.key = key;
    el.replaceChildren(...bulletins.map(bulletin));
  }
  el.hidden = !bulletins.length;
  for (const n of el.children as HTMLCollectionOf<HTMLElement>) {
    for (let size = most; size >= 2; size -= 0.5) {
      n.style.fontSize = `${size}${unit}`;
      if (n.scrollHeight <= n.clientHeight) break;
    }
  }
}

function bulletin({ kind, text, by, at }: Bulletin): Node {
  const node = document.importNode((document.getElementById(`bulletin-${kind}`) as HTMLTemplateElement).content, true);
  const small = node.querySelector('small')!, [first, ...rest] = text.trim().split('\n');
  small.textContent = `${by || small.dataset.operator} ${at}`;
  const line = (tag: string, t: string) => Object.assign(document.createElement(tag), { textContent: t });
  const more = rest.join('\n').trim();
  node.querySelector('.words')!.append(line('strong', first), ...(more ? [line('span', more)] : []));
  return node;
}
