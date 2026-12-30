if (matchMedia("(prefers-color-scheme: dark)").matches)
  document.documentElement.classList.add("inverse");
const $ = (s) => document.querySelector(s);
const nav = $("#nav");
if (nav) {
  const stack = [];
  for (const link of Array.from(nav.querySelectorAll("nav a"))) {
    const level = Number(link.className.slice(5));
    stack.splice(level);
    const parent = stack[level - 1];
    if (parent) {
      if (!parent.group) {
        const group = document.createElement("details"),
          label = document.createElement("summary");
        label.textContent = "子目录";
        group.open = true;
        group.append(label);
        parent.link.after(group);
        parent.group = group;
      }
      parent.group.append(link);
      link.className = "branch";
    }
    stack[level] = { link };
  }
}
if (nav) {
  const mobile = matchMedia("(max-width: 800px)");
  nav.open = !mobile.matches || location.hash === "#nav";
  mobile.addEventListener("change", () => (nav.open = !mobile.matches));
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
  if (button.id === "retry") location.reload();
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
  a.textContent = " #";
  a.ariaLabel = "复制此节链接";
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
