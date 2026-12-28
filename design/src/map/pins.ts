// What the maps need from the page, without Leaflet.

export type Spot = { lat: number; lng: number; cards: HTMLElement[] };

/** The listed venues that have a pin; those at the same spot share one. */
export function spots(root: ParentNode): Spot[] {
  const at = new Map<string, Spot>();
  for (const card of root.querySelectorAll<HTMLElement>('li[data-lat]')) {
    const { lat, lng } = card.dataset;
    const key = `${lat},${lng}`;
    const spot = at.get(key) ?? { lat: Number(lat), lng: Number(lng), cards: [] };
    spot.cards.push(card);
    at.set(key, spot);
  }
  return [...at.values()];
}
