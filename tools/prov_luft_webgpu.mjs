// Kör ett vindjobb (KL3/v1) i en riktig webbläsare med WebGPU och skriver uppladdningen till fil.
// Används av tools/prov_luft_webgpu.py. Kräver Playwright med Chromium.
//   node tools/prov_luft_webgpu.mjs <luftKlient.js> <shader.wgsl> <jobb.bin> <ut.bin>
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";

const [, , modulFil, shaderFil, jobbFil, utFil] = process.argv;
const { chromium } = createRequire(import.meta.url)("playwright");
const filer = {
  "/luftKlient.js": ["text/javascript", readFileSync(modulFil)],
  "/shader.wgsl": ["text/plain; charset=utf-8", readFileSync(shaderFil)],
  "/jobb.bin": ["application/octet-stream", readFileSync(jobbFil)],
  "/": ["text/html", Buffer.from("<!doctype html><title>prov</title>")],
};
const webblasare = await chromium.launch({
  args: ["--enable-unsafe-webgpu", "--enable-features=Vulkan", "--ignore-gpu-blocklist"],
});
try {
  const sida = await webblasare.newPage();
  sida.on("console", (m) => console.error(`[webbläsaren] ${m.text()}`));
  await sida.route("http://localhost/**", (r) => {
    const fil = filer[new URL(r.request().url()).pathname];
    return fil ? r.fulfill({ contentType: fil[0], body: fil[1] }) : r.fulfill({ status: 404, body: "" });
  });
  await sida.goto("http://localhost/");
  const svar = await sida.evaluate(async () => {
    const m = await import("/luftKlient.js");
    const shader = await (await fetch("/shader.wgsl")).text();
    const sha = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(shader)))]
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
    const jobb = m.tolkaLuftJobb(await (await fetch("/jobb.bin")).arrayBuffer());
    if (!navigator.gpu) throw new Error("navigator.gpu saknas");
    const adapter = await navigator.gpu.requestAdapter();
    if (!adapter) throw new Error("ingen WebGPU-adapter");
    const storst = m.luftMinne(jobb).storst;
    const enhet = await adapter.requestDevice({
      requiredLimits: { maxStorageBufferBindingSize: storst, maxBufferSize: storst },
    });
    const gpu = { vendor: adapter.info?.vendor ?? "", architecture: adapter.info?.architecture ?? "" };
    const falt = await m.korLuftJobb(enhet, shader, jobb, { kontrollMs: 200 });
    const data = m.packaLuftFalt(jobb, falt, gpu);
    let s = "";
    for (let i = 0; i < data.length; i += 0x8000) s += String.fromCharCode(...data.subarray(i, i + 0x8000));
    return { b64: btoa(s), sha, lika: sha === jobb.shader_sha256, mlups: falt.mlups, tid_s: falt.tid_s, gpu };
  });
  writeFileSync(utFil, Buffer.from(svar.b64, "base64"));
  console.log(JSON.stringify({ shader_sha256: svar.sha, samma_karna: svar.lika, mlups: svar.mlups, tid_s: svar.tid_s, gpu: svar.gpu }));
} finally {
  await webblasare.close();
}
