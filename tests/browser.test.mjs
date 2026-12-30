import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fixLayout, pageAddress, serverOrigin } from "../extension/persian.mjs";

test("Persian and English keys work offline in both directions", () => {
  assert.equal(fixLayout("sghl 123"), "سلام ۱۲۳");
  assert.equal(fixLayout("سلام ۱۲۳", true), "sghl 123");
  assert.equal(fixLayout(";jhf"), "کتاب");
  assert.equal(fixLayout("متن\nsghl!"), "متن\nسلام!");
});

test("drop parameters and fragments before showing a clipping", () => {
  assert.equal(pageAddress("https://example.org/p?ref=site#heading"), "https://example.org/p");
  assert.throws(() => pageAddress("chrome://settings"));
  assert.throws(() => pageAddress("file:///note"));
  assert.throws(() => pageAddress("https://someone@example.org/"));
});

test("only HTTPS server origins are accepted", () => {
  assert.equal(serverOrigin("https://archive.example.org/"), "https://archive.example.org");
  assert.throws(() => serverOrigin("http://archive.example.org/"));
  assert.throws(() => serverOrigin("https://example.org/app/"));
  assert.throws(() => serverOrigin("https://example.org/#fragment"));
});

test("Chrome grants host access at pairing, not installation", () => {
  const manifest = JSON.parse(readFileSync(new URL("../extension/manifest.json", import.meta.url)));
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.host_permissions, undefined);
  assert.equal(manifest.content_scripts, undefined);
  assert.deepEqual(manifest.optional_host_permissions, ["https://*/*"]);
  assert.ok(manifest.permissions.includes("activeTab"));
});
