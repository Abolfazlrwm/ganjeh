"use strict";

const ui = id => document.getElementById(id);
const dialog = ui("detail");
const list = ui("items");
const messages = {
  401: "برای ورود، در چت خصوصی ربات دستور /web را بفرست و لینک تازه را باز کن.",
  403: "از نشانی اصلی گنجه وارد شو. لینک تازه را از ربات بگیر.",
  404: "این مورد دیگر در آرشیو نیست. فهرست را تازه کن.",
  409: "این مورد تغییر کرده است. دوباره بازش کن و تغییرات را بررسی کن.",
  422: "تاریخ را به شکل ۱۴۰۵/۰۹/۱۸ بنویس یا خالی بگذار.",
  429: "درخواست‌ها زیاد است. کمی بعد دوباره امتحان کن."
};
let selected;
let filters = {};
let busy = false;

function clearArchive() {
  ui("archive").hidden = ui("logout").hidden = true;
  dialog.close();
  ui("editor").reset();
  ui("filters").reset();
  ui("heading").textContent = "";
  ui("url").textContent = "";
  ui("hint").textContent = "";
  list.replaceChildren();
  ui("status").textContent = messages[401];
  selected = null;
  filters = {};
}

async function request(path, data, grant) {
  const headers = { "Content-Type": "application/json" };
  if (grant) headers.Authorization = `Bearer ${grant}`;
  const response = await fetch(`/v1/${path}`, {
    method: "POST", cache: "no-store", redirect: "error", headers,
    body: JSON.stringify(data ?? {})
  });
  if (!response.ok) throw response.status;
  if (response.status !== 204) return response.json();
}

async function run(action) {
  if (busy) return;
  busy = true;
  ui("archive").setAttribute("aria-busy", "true");
  try {
    await action();
  } catch (error) {
    if (error === 401) clearArchive();
    const text = error === 422 && dialog.open
      ? "متن نباید خالی باشد. حداکثر ۱۲ برچسب، هرکدام تا ۶۴ حرف وارد کن."
      : messages[error] || "درخواست انجام نشد. اتصال را بررسی کن و دوباره امتحان کن.";
    ui(dialog.open ? "hint" : "status").textContent = text;
  } finally {
    busy = false;
    ui("archive").removeAttribute("aria-busy");
  }
}

function card(item) {
  const row = document.createElement("li");
  const button = document.createElement("button");
  const title = document.createElement("bdi");
  const info = document.createElement("small");
  title.textContent = item.label;
  info.textContent = [item.date, ...item.tags.map(tag => `#${tag}`)].join(" · ");
  button.append(title, info);
  button.onclick = () => run(() => openItem(item.id));
  row.append(button);
  return row;
}

async function browse(append = false) {
  if (!append) {
    filters = { query: ui("query").value.trim(), tag: ui("tag").value, day: ui("day").value.trim() };
    list.replaceChildren();
    ui("more").hidden = true;
  }
  ui("status").textContent = "در حال خواندن آرشیو…";
  const result = await request("items", { ...filters, offset: list.childElementCount });
  list.append(...result.items.map(card));
  ui("more").hidden = !result.more;
  ui("archive").hidden = ui("logout").hidden = false;
  if (!list.childElementCount) {
    ui("status").textContent = Object.values(filters).some(Boolean)
      ? "چیزی پیدا نشد. عبارت را تغییر بده یا فیلترها را پاک کن."
      : "آرشیوت خالی است. برای شروع، یک یادداشت برای ربات بفرست.";
  } else {
    const count = list.childElementCount.toLocaleString("fa-IR");
    ui("status").textContent = filters.query ? `${count} نتیجه (حداکثر ۲۰ مورد)` : `${count} مورد از آرشیو`;
  }
}

async function openItem(id) {
  const item = await request("item", { id });
  selected = { id, revision: item.revision };
  ui("heading").textContent = item.date;
  ui("url").textContent = item.url ?? "";
  ui("body").value = item.body;
  ui("body").readOnly = !item.editable || !item.ready;
  ui("tags").value = item.tags.join("، ");
  ui("tags").readOnly = !item.ready;
  ui("save").hidden = !item.ready;
  ui("hint").textContent = item.ready
    ? (item.editable ? "" : "فقط برچسب‌های این مورد قابل ویرایش است.")
    : "متن آماده نیست. بعداً دوباره بررسی کن.";
  dialog.showModal();
}

ui("editor").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const tags = ui("tags").value.split(/[,،]/).map(tag => tag.trim()).filter(Boolean);
    const body = ui("body").readOnly ? null : ui("body").value;
    await request("edit", { ...selected, tags, body });
    dialog.close();
    await browse();
  });
};
ui("delete").onclick = () => run(async () => {
  if (!confirm("این مورد و اطلاعات وابسته‌اش از آرشیو حذف شود؟ این کار برگشت‌پذیر نیست.")) return;
  await request("delete", selected);
  dialog.close();
  await browse();
});
ui("close").onclick = () => dialog.close();
ui("filters").onsubmit = event => {
  event.preventDefault();
  run(() => browse());
};
ui("filters").onreset = () => {
  if (!ui("archive").hidden) queueMicrotask(() => run(() => browse()));
};
ui("more").onclick = () => run(() => browse(true));
ui("logout").onclick = () => run(async () => {
  await request("logout");
  clearArchive();
});
window.addEventListener("pagehide", clearArchive);
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});

run(async () => {
  const grant = location.hash.slice(1);
  if (grant) {
    history.replaceState(null, "", location.pathname);
    await request("session", null, grant);
  }
  await browse();
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/app/sw.js");
