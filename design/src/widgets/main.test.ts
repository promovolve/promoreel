import { expect, test } from 'vitest';
import { fixture } from '../../../../cuelay/src/creative/fixture';
import { playEntries } from './main';

test('stop leaves the player with nothing to loop', () => {
  const player = {
    playlist: undefined as unknown[] | undefined, style: {}, shadowRoot: null,
    addEventListener() {}, removeEventListener() {},
  } as unknown as Parameters<typeof playEntries>[0];
  const ad = { videoUrl: 'https://cdn.example/a.mp4', creative: fixture(), adParameters: '{}' };
  const stop = playEntries(player, {} as HTMLElement, [ad]);
  expect(player.playlist).toHaveLength(1);
  stop();
  expect(player.playlist).toEqual([]);
});
