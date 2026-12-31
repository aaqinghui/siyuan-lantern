if (matchMedia("(prefers-color-scheme: dark)").matches)
  document.documentElement.classList.add("inverse");
const $ = (s) => document.querySelector(s);
const reveal = $("#reveal");
if (reveal) {
  const field = $("#password");
  reveal.hidden = false;
  reveal.addEventListener("click", () => {
    const { selectionStart, selectionEnd } = field;
    const visible = field.type === "password";
    field.type = visible ? "text" : "password";
    reveal.textContent = visible ? "隐藏" : "显示";
    field.focus({ preventScroll: true });
    field.setSelectionRange(selectionStart, selectionEnd);
  });
}

// Referrer-Policy hides the previous URL. Mark only the site's results
// entry, leaving the search terms and scroll position in browser history.
const search = $('form[role="search"]');
const historyNav = window.navigation;
if (
  search &&
  !document.body.classList.contains("share") &&
  historyNav?.currentEntry
) {
  if ($(".results")) {
    historyNav.updateCurrentEntry({ state: { readerResults: search.action } });
  } else if ($(".article-head")) {
    const previous = historyNav.entries()[historyNav.currentEntry.index - 1];
    if (previous?.getState()?.readerResults === search.action) {
      const back = document.createElement("button");
      back.type = "button";
      back.className = "back-search";
      back.textContent = "返回搜索结果";
      back.addEventListener("click", () => historyNav.traverseTo(previous.key));
      $(".article-head").before(back);
    }
  }
}
const nav = $("#nav");
for (const pre of document.querySelectorAll(".prose pre")) pre.tabIndex = 0;
if (nav) {
  const stack = [];
  for (const link of Array.from(nav.querySelectorAll("nav a"))) {
    link.title = link.textContent;
    const text = document.createElement("span");
    text.textContent = link.textContent;
    link.replaceChildren(text);
    const level = Number(link.className.slice(5));
    stack.splice(level);
    const parent = stack[level - 1];
    if (parent) {
      if (!parent.group) {
        const group = document.createElement("details"),
          label = document.createElement("summary");
        label.setAttribute("aria-label", parent.link.textContent + "的子目录");
        label.title = "展开或收起子目录";
        group.open = true;
        group.append(label);
        const row = document.createElement("div");
        row.className = "group";
        parent.link.replaceWith(row);
        row.append(parent.link, group);
        parent.group = group;
      }
      parent.group.append(link);
      link.className = "branch";
    }
    stack[level] = { link };
  }
  const mobile = matchMedia("(max-width: 900px)");
  nav.open = !mobile.matches || location.hash === "#nav";
  mobile.addEventListener("change", () => (nav.open = !mobile.matches));
  const current = nav.querySelector("[aria-current=page]");
  const revealCurrent = () => {
    if (!current || !nav.open) return;
    const pane = mobile.matches ? nav.querySelector("nav") : nav.parentElement;
    const rect = current.getBoundingClientRect(),
      bounds = pane.getBoundingClientRect();
    if (rect.top < bounds.top || rect.bottom > bounds.bottom)
      pane.scrollTop += rect.top - bounds.top - pane.clientHeight / 3;
  };
  nav.addEventListener("toggle", revealCurrent);
  revealCurrent();
}
addEventListener("pagehide", () => {
  document.documentElement.hidden = true;
});
addEventListener("pageshow", (e) => {
  if (e.persisted) location.reload();
});
const copy = async (text) => {
  try {
    await navigator.clipboard.writeText(text);
    $("#notice").textContent = "已复制";
  } catch {
    const previous = document.activeElement,
      area = document.createElement("textarea");
    area.className = "clipboard";
    area.value = text;
    area.readOnly = true;
    document.body.append(area);
    area.select();
    try {
      $("#notice").textContent = document.execCommand("copy")
        ? "已复制"
        : "复制失败，请选中文本后手动复制";
    } catch {
      $("#notice").textContent = "复制失败，请选中文本后手动复制";
    }
    area.remove();
    previous?.focus();
  }
  setTimeout(() => ($("#notice").textContent = ""), 2200);
};
document.addEventListener("click", (e) => {
  const button = e.target.closest("button,a");
  if (!button) return;
  if (button.id === "retry") {
    e.preventDefault();
    location.reload();
  }
  if (button.id === "mode")
    document.documentElement.classList.toggle("inverse");
  if (button.matches(".copycode"))
    copy(button.parentNode.querySelector("code").textContent);
  if (button.matches(".copylink")) copy(button.dataset.link);
  if (button.matches(".zoom")) {
    e.preventDefault();
    const modal = $("dialog");
    modal.querySelector("img").src = button.href;
    modal.showModal();
    modal.querySelector("button").onclick = () => modal.close();
    modal.onclose = () => {
      // Browsers normally restore the opener. Do not steal focus back if
      // the reader has already tabbed to the next attachment.
      if (
        document.activeElement === document.body ||
        modal.contains(document.activeElement)
      )
        button.focus();
    };
  }
});
for (const h of document.querySelectorAll(".prose [id]")) {
  const a = document.createElement("a");
  a.href = ($(".copylink")?.dataset.link || location.pathname) + "#" + h.id;
  a.className = "anchor";
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("width", "18");
  svg.setAttribute("height", "18");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const chain = document.createElementNS(svg.namespaceURI, "path");
  chain.setAttribute(
    "d",
    "M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.8 1.8M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.8-1.8",
  );
  chain.setAttribute("stroke", "currentColor");
  chain.setAttribute("stroke-width", "2");
  chain.setAttribute("stroke-linecap", "round");
  chain.setAttribute("fill", "none");
  svg.append(chain);
  a.append(svg);
  a.title = "复制此节链接";
  a.setAttribute("aria-label", "复制此节链接 · " + h.textContent);
  a.onclick = (e) => {
    e.preventDefault();
    copy(a.href);
  };
  h.append(a);
}

const returnPoint = $("#return-point");
if (returnPoint) {
  let point;
  const outline = Array.from(document.querySelectorAll(".outline a"));
  const toc = $(".outline");
  if (outline.length >= 3) {
    const wide = matchMedia("(min-width: 1200px)");
    const sync = () => (toc.open = !!nav && wide.matches);
    sync();
    wide.addEventListener("change", sync);
  }
  const headings = outline.map((link) =>
    document.getElementById(link.hash.slice(1)),
  );
  const mainLevel = headings.reduce(
    (level, h) => Math.min(level, Number(h.tagName[1])),
    6,
  );
  headings.forEach((h, i) => {
    if (Number(h.tagName[1]) > mainLevel) outline[i].classList.add("sub");
  });
  let active;
  const markCurrent = () => {
    let start = 0,
      end = headings.length;
    while (start < end) {
      const mid = (start + end) >> 1;
      if (headings[mid].getBoundingClientRect().top <= 56) start = mid + 1;
      else end = mid;
    }
    const next = outline[start - 1];
    if (next === active) return;
    active?.removeAttribute("aria-current");
    active = next;
    active?.setAttribute("aria-current", "location");
  };
  addEventListener("scroll", markCurrent, { passive: true });
  markCurrent();
  outline.forEach((link, i) =>
    link.addEventListener("click", (e) => {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0)
        return;
      point = { i, x: scrollX, y: scrollY, hash: location.hash };
      returnPoint.hidden = false;
    }),
  );
  const restore = () => {
    if (!point) return;
    const { i, x, y } = point;
    point = undefined;
    returnPoint.hidden = true;
    const item = outline[i];
    if (!item) return;
    item.closest("details").open = true;
    item.focus({ preventScroll: true });
    const go = () => scrollTo({ left: x, top: y, behavior: "instant" });
    go();
    requestAnimationFrame(() => requestAnimationFrame(go));
  };
  returnPoint.addEventListener("click", () => {
    if (!point) return;
    history.replaceState(
      history.state,
      "",
      location.pathname + location.search + point.hash,
    );
    restore();
  });
  addEventListener("popstate", () => {
    if (point && location.hash === point.hash) restore();
  });
}
