// Bundles src/main.js into dist/app.js with esbuild and copies the page.
import { copyFile, mkdir } from "node:fs/promises";
import * as esbuild from "esbuild";

await mkdir("dist", { recursive: true });
await esbuild.build({
  entryPoints: ["src/main.js"],
  bundle: true,
  format: "iife",
  outfile: "dist/app.js",
  logLevel: "warning",
});
await copyFile("src/index.html", "dist/index.html");
console.log(`build: esbuild ${esbuild.version} wrote dist/app.js and dist/index.html`);
