// A panel the page reopens (a refused reject, with what was typed): open it on load.
document.querySelector("[popover][data-open]")?.showPopover();

// ヘルプ opens over the page you are on, at its chapter, and 閉じる (or Escape) closes it:
// the page underneath keeps what was typed and where it was scrolled. Without this script
// the link opens /help, whose 閉じる goes back to the page. On /help itself it is plain.
const help = document.querySelector('a[href^="/help?"]');
help?.addEventListener("click", async (e) => {
  e.preventDefault();
  const [url, at] = help.href.split("#");
  let doc;
  try {
    doc = new DOMParser().parseFromString(await (await fetch(url)).text(), "text/html");
  } catch {
    location.href = help.href; // offline or refused: the page itself
    return;
  }
  const book = document.createElement("dialog");
  book.className = "manual";
  book.setAttribute("aria-label", help.textContent.trim());
  book.innerHTML = doc.querySelector("main").innerHTML;
  // its chapters' ids are prefixed, so they never meet the page's own (ホーム has #money too)
  for (const el of book.querySelectorAll("[id]")) el.id = `help-${el.id}`;
  // its contents scroll the book, leaving the page's address alone
  for (const a of book.querySelectorAll('a[href^="#"]')) {
    const id = `help-${a.hash.slice(1)}`;
    a.href = `#${id}`;
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      book.querySelector(`#${id}`)?.scrollIntoView({ block: "start" });
    });
  }
  const close = document.createElement("button");
  close.type = "button";
  close.className = "plain";
  close.textContent = book.querySelector(".help-head a").textContent;
  book.querySelector(".help-head a").replaceWith(close);
  close.addEventListener("click", () => book.close());
  book.addEventListener("close", () => {
    book.remove();
    help.focus();
  });
  document.getElementById("pages")?.hidePopover?.(); // the folded menu, if open
  document.body.append(book);
  book.showModal();
  book.querySelector(`#help-${at}`)?.scrollIntoView({ block: "start" });
  close.focus({ preventScroll: true });
});
