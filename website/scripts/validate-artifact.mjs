import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const projectRoot = resolve(fileURLToPath(new URL("..", import.meta.url)));
const fixture = process.argv.includes("--fixture");
const dist = fixture ? "dist-fixture" : "dist";
const workerPath = resolve(projectRoot, dist, "server/index.js");
const manifestPath = resolve(projectRoot, dist, ".openai/hosting.json");

const [source, manifest] = await Promise.all([
  readFile(workerPath, "utf8"),
  readFile(manifestPath, "utf8"),
]);
assert.equal(JSON.parse(manifest).project_id.startsWith("REPLACE_WITH_"), fixture);

// A data URL forces ESM parsing even though the generated output has no package.json.
const moduleUrl = `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const workerModule = await import(moduleUrl);
assert.equal(
  typeof workerModule.default?.fetch,
  "function",
  `${pathToFileURL(workerPath)} must export default.fetch`,
);

const catalog = JSON.parse(await readFile(resolve(projectRoot,"worker/native-tools.json"),"utf8"));
const discovery = await workerModule.default.fetch(new Request("https://fixture.invalid/mcp", {
  method:"POST", headers:{"content-type":"application/json"},
  body:JSON.stringify({jsonrpc:"2.0",id:1,method:"tools/list"}),
}), {BUCKET:{get:async()=>null}});
assert.equal(discovery.status,200);
const {result:{tools}} = await discovery.json();
assert.deepEqual(tools.slice(0,catalog.tools.length),catalog.tools);
assert.deepEqual(tools.slice(catalog.tools.length).map(t=>t.name),
  ["upload_cr3","import_photo","preview_photo","export_photo"]);
console.log(`Verified ${catalog.tools.length} unchanged native descriptors and four Companion helpers in the release.`);

const download = "https://fixture.invalid/darkroom-companion.zip";
assert.equal((await workerModule.default.fetch(new Request(download), {})).status, 401);
const signedIn = new Request(download, {headers: {"oai-authenticated-user-id": "fixture-owner"}});
const response = await workerModule.default.fetch(signedIn, {});
assert.equal(response.status, 200);
assert.equal(response.headers.get("content-type"), "application/zip");
assert.match(response.headers.get("content-disposition"), /attachment; filename="darkroom-companion\.zip"/);
assert.match(response.headers.get("cache-control"), /private/);
const archive = Buffer.from(await response.arrayBuffer());
assert.equal(archive.readUInt32LE(0), 0x04034b50);
assert.equal(archive.readUInt32LE(archive.length - 22), 0x06054b50);
for (const filename of ["plugin.json", ".app.json", "skills/darkroom-companion/SKILL.md"]) {
  assert.ok(archive.includes(Buffer.from(filename)), filename);
  const localName = fixture && filename === ".app.json" ? ".app.example.json" : filename;
  assert.ok(archive.includes(await readFile(resolve(projectRoot, "../chatgpt-plugin", localName))), filename);
}
console.log("Artifact exports default.fetch and serves the checked plugin ZIP to signed-in users.");

const ownerHeaders = {"oai-authenticated-user-id":"fixture-owner"};
for (const [path,type] of [["/","text/html"],["/gallery.js","application/javascript"],["/gallery.css","text/css"]]) {
  const res = await workerModule.default.fetch(new Request("https://fixture.invalid"+path,{headers:ownerHeaders}),{});
  assert.equal(res.status,200);
  assert.ok(res.headers.get("content-type").startsWith(type));
  const content = await res.text();
  if (path==="/") {
    assert.ok(content.includes('/gallery.js') && content.includes('/gallery.css'));
    assert.ok(res.headers.get("content-security-policy").includes("connect-src 'self'"));
  } else {
    assert.ok(content.length>10000);
    const required = path.endsWith(".js")
      ? ["Photo library","Comparison divider","Side by side","Swap previews"]
      : [".viewer-body",".compare-images.sides",".split-line"];
    for (const term of required) assert.ok(content.includes(term), term);
  }
}
console.log("The release includes the library, viewer, comparison views and private browser assets.");
