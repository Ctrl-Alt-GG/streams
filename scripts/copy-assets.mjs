import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = resolve(root, "generated_static", "catalog", "vendor");

function copyAsset(sourceRel, destRel, { stripSourceMap = false } = {}) {
  const source = resolve(root, "node_modules", sourceRel);
  const dest = resolve(outDir, destRel);
  mkdirSync(dirname(dest), { recursive: true });
  if (stripSourceMap) {
    const content = readFileSync(source, "utf8").replace(/\n?\/\/# sourceMappingURL=.*$/m, "");
    writeFileSync(dest, content, "utf8");
  } else {
    copyFileSync(source, dest);
  }
}

copyAsset("hls.js/dist/hls.min.js", "js/hls.min.js", { stripSourceMap: true });
copyAsset("hls.js/LICENSE", "js/hls.LICENSE");
copyAsset("htmx.org/dist/htmx.min.js", "js/htmx.min.js", { stripSourceMap: true });
copyAsset("idiomorph/dist/idiomorph-ext.min.js", "js/idiomorph-ext.min.js", {
  stripSourceMap: true,
});

copyAsset(
  "@fontsource-variable/inter/files/inter-latin-wght-normal.woff2",
  "fonts/inter-latin-wght-normal.woff2",
);
copyAsset(
  "@fontsource-variable/inter/files/inter-latin-ext-wght-normal.woff2",
  "fonts/inter-latin-ext-wght-normal.woff2",
);
copyAsset(
  "@fontsource-variable/jetbrains-mono/files/jetbrains-mono-latin-wght-normal.woff2",
  "fonts/jetbrains-mono-latin-wght-normal.woff2",
);
copyAsset(
  "@fontsource-variable/jetbrains-mono/files/jetbrains-mono-latin-ext-wght-normal.woff2",
  "fonts/jetbrains-mono-latin-ext-wght-normal.woff2",
);
