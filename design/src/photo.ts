// A venue's photo on Settings → 店舗: the chosen file goes up through the asset uploader, and the
// form's hidden `photo` takes its stored path, which the server checks on save.
import { upload } from './upload';

const EXTS: Record<string, string> = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp' };

// on the document: a form htmx draws in later works too
document.addEventListener('change', async (e) => {
  const input = e.target as HTMLInputElement;
  if (!input.matches?.('input[data-photo]')) return;
  const form = input.form!;
  const hidden = form.querySelector<HTMLInputElement>('input[name=photo]')!;
  const save = form.querySelector('button')!;
  let alert = form.querySelector<HTMLElement>('.photo-error');
  alert?.remove();
  const file = input.files?.[0];
  const ext = file && EXTS[file.type];
  if (!file || !ext) return;
  save.disabled = true;
  try {
    const sha = await upload(new Uint8Array(await file.arrayBuffer()), ext, fetch.bind(window));
    hidden.value = `/media/assets/${sha}.${ext}`;
    // the new photo shows in place of the old one, and wins over a ticked "remove"
    let img = form.querySelector<HTMLImageElement>('img.venue-photo');
    if (!img) {
      img = Object.assign(document.createElement('img'), { alt: '', className: 'venue-photo' });
      hidden.after(img);
    }
    img.src = URL.createObjectURL(file);
    const remove = form.querySelector<HTMLInputElement>('input[name=remove_photo]');
    if (remove) remove.checked = false;
  } catch (e) {
    alert = Object.assign(document.createElement('p'), { className: 'error photo-error', textContent: (e as Error).message });
    alert.setAttribute('role', 'alert');
    input.closest('label')!.after(alert);
  } finally {
    save.disabled = false;
  }
});
