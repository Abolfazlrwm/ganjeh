export class Notice extends Error {}

const english = "qwertyuiop[]asdfghjkl;'zxcvbnm,1234567890";
const persian = "ضصثقفغعهخحجچشسیبلاتنمکگظطزرذدپو۱۲۳۴۵۶۷۸۹۰";

export function fixLayout(text, reverse = false) {
  const [from, to] = reverse ? [persian, english] : [english, persian];
  return Array.from(text, c => {
    const index = from.indexOf(c.toLowerCase());
    return index < 0 ? c : to[index];
  }).join("");
}

export function pageAddress(input) {
  const url = new URL(input);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) {
    throw new Notice("فقط یک صفحه‌ی وب با نشانی عمومی انتخاب کن.");
  }
  return url.origin + url.pathname;
}

export function serverOrigin(input) {
  const url = new URL(input);
  if (url.protocol !== "https:" || url.pathname !== "/" || url.search || url.hash ||
      url.username || url.password) {
    throw new Notice("فقط نشانی اصلی سرور خودت را با https وارد کن.");
  }
  return url.origin;
}
