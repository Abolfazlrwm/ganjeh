import { fixLayout, Notice, pageAddress, serverOrigin } from "./persian.mjs";

const ui = id => document.getElementById(id);
const notice = message => { ui("notice").textContent = message; };
const permission = host => ({ origins: [`https://${new URL(host).hostname}/*`] });
let connection;
let busy = false;

function closePreview() {
  ui("preview").reset();
  ui("preview").hidden = true;
}

function showConnection(value) {
  connection = value;
  ui("connected").hidden = ui("forget").hidden = !value;
  ui("pairing").hidden = Boolean(value);
  ui("hits").replaceChildren();
  ui("search").reset();
  ui("grant").value = "";
  closePreview();
  notice(value ? `متصل به ${value.server}` : "");
}

async function forget() {
  const previous = connection;
  showConnection(null);
  await chrome.storage.session.remove("connection");
  if (previous) await chrome.permissions.remove(permission(previous.server));
  notice("اتصال این مرورگر قطع شد. برای لغو کلید، در ربات /disconnect را بفرست.");
}

async function run(task) {
  if (busy) return;
  busy = true;
  try {
    await task();
  } catch (error) {
    notice(error instanceof Notice
      ? error.message
      : "نشانی سرور، دسترسی زبانه و اتصال اینترنت را بررسی کن و دوباره امتحان کن.");
  } finally {
    busy = false;
  }
}

async function request(path, data, target = connection) {
  const response = await fetch(`${target.server}/v1/browser/${path}`, {
    method: "POST", redirect: "error", credentials: "omit", cache: "no-store",
    headers: { Authorization: `Bearer ${target.grant}`, "Content-Type": "application/json" },
    body: JSON.stringify(data)
  });
  if (response.status === 401) {
    if (connection) await forget();
    throw new Notice("با دستور /browser کلید تازه بگیر و دوباره وصل شو.");
  }
  if (response.status === 429) throw new Notice("به سقف درخواست‌ها رسیدی. بعداً دوباره امتحان کن.");
  if (!response.ok) throw new Notice("درخواست انجام نشد. نشانی و فعال بودن افزونه روی سرور را بررسی کن.");
  if (response.status !== 204) return response.json();
}

ui("pair").onclick = () => run(async () => {
  const server = serverOrigin(ui("server").value.trim());
  const grant = ui("grant").value.trim();
  if (!/^\d{1,19}\.[a-zA-Z0-9_-]{43}$/.test(grant)) throw new Notice("کلید را کامل از ربات کپی کن.");
  const access = permission(server);
  if (!await chrome.permissions.request(access)) throw new Notice("برای اتصال، دسترسی به سرور خودت را تأیید کن.");
  try {
    const next = { server, grant };
    await request("check", {}, next);
    await chrome.storage.session.set({ connection: next });
    showConnection(next);
  } catch (error) {
    ui("grant").value = "";
    await chrome.permissions.remove(access);
    throw error;
  }
});
ui("forget").onclick = () => run(forget);

async function preview(withSelection) {
  closePreview();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !tab.url) throw new Notice("در زبانه‌ی دلخواه روی نماد گنجه بزن و دوباره امتحان کن.");
  const url = pageAddress(tab.url);
  let text = "";
  if (withSelection) {
    try {
      const [frame] = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: () => window.getSelection()?.toString().slice(0, 10001) || ""
      });
      text = frame.result;
    } catch {
      throw new Notice("این صفحه اجازه‌ی خواندن متن نمی‌دهد. فقط لینک را ذخیره کن.");
    }
    if (!text.trim()) throw new Notice("اول بخشی از صفحه را انتخاب کن.");
    if (text.length > 10000) throw new Notice("بخش کوتاه‌تری انتخاب کن. سقف متن ۱۰ هزار حرف است.");
  }
  ui("url").value = url;
  ui("title").value = (tab.title || "").slice(0, 300);
  ui("body").value = text;
  ui("preview").hidden = false;
  notice("هنوز چیزی ارسال نشده است.");
}
ui("page").onclick = () => run(() => preview(false));
ui("selection").onclick = () => run(() => preview(true));
ui("cancel").onclick = closePreview;
ui("preview").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const url = pageAddress(ui("url").value);
    const title = ui("title").value.trim();
    const body = ui("body").value.trim();
    const result = await request("clip", { url, title, body });
    closePreview();
    notice(`ذخیره شد. شماره‌ی یادداشت: ${BigInt(result.id).toLocaleString("fa-IR", { useGrouping: false })}`);
  });
};
ui("search").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const query = ui("query").value.trim();
    const hits = ui("hits");
    hits.replaceChildren();
    if (!query) throw new Notice("عبارتی برای جست‌وجو بنویس.");
    const results = await request("search", { query });
    for (const hit of results) {
      const row = document.createElement("li");
      const title = document.createElement("bdi");
      const text = document.createElement("p");
      title.textContent = `${hit.title} · ${hit.date}`;
      text.textContent = hit.text;
      row.append(title, text);
      hits.append(row);
    }
    notice(results.length ? "" : "چیزی پیدا نشد. عبارت دیگری بنویس.");
  });
};
function correct(reverse) {
  const input = ui("layout");
  input.value = fixLayout(input.value, reverse);
  input.select();
}
ui("fa").onclick = () => correct(false);
ui("en").onclick = () => correct(true);

const stored = await chrome.storage.session.get("connection");
showConnection(stored.connection);
