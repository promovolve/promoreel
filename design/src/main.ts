// The page's entry: the editor's styles, and the plugin mounted with the page's data (design.html).
import '../../../cuelay/src/editor/editor.css';
import { host } from './host';

host(document.getElementById('app')!, JSON.parse(document.getElementById('design-data')!.textContent!));
