import type { Files } from './files';
import type { Periods } from './periods';
import type { SavedList } from './saved';

/** A screen that is no longer paired keeps nothing of the 配信面 it was: no list, no files, no offline periods. */
export async function forget(parts: { saved: SavedList; files: Files | undefined; periods: Periods }): Promise<void> {
  parts.saved.clear();
  parts.periods.clear();
  await parts.files?.clear();
}
