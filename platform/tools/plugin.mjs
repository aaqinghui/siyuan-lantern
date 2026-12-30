import { build } from "vite";
import { readFile, mkdir, writeFile, copyFile } from "node:fs/promises";
import { zipSync } from "fflate";
import { resolve, relative } from "node:path";
const out = "dist/plugin";
await build({
  configFile: false,
  plugins: [
    {
      name: "lantern-plugin-inputs",
      async generateBundle(_, bundle) {
        const modules = new Set();
        for (const chunk of Object.values(bundle)) {
          if (chunk.type !== "chunk") continue;
          for (const id of Object.keys(chunk.modules)) {
            if (id.startsWith("\0")) {
              if (
                !/^\0(?:rolldown:runtime|vite\/modulepreload-polyfill)$/.test(
                  id,
                ) ||
                chunk.modules[id].renderedLength
              )
                throw Error("Unexpected bundled runtime helper");
              continue;
            }
            const name = relative(process.cwd(), id).replaceAll("\\", "/");
            if (!/^plugin\/src\/[\w.-]+\.(?:ts|css)$/.test(name))
              throw Error(
                "Unexpected bundled third-party plugin code: " + name,
              );
            modules.add(name);
          }
        }
        if (!modules.has("plugin/src/index.ts"))
          throw Error("No reviewed plugin entry");
        await mkdir("artifacts", { recursive: true });
        await writeFile(
          "artifacts/plugin-inputs.json",
          JSON.stringify([...modules].sort(), null, 2) + "\n",
        );
      },
    },
  ],
  build: {
    outDir: out,
    emptyOutDir: true,
    sourcemap: false,
    lib: {
      entry: resolve("plugin/src/index.ts"),
      formats: ["cjs"],
      fileName: () => "index.js",
      cssFileName: "index",
    },
    rollupOptions: { external: ["siyuan"], output: { exports: "default" } },
  },
});
await mkdir(out + "/i18n", { recursive: true });
const files = {};
for (const name of [
  "plugin.json",
  "README.md",
  "i18n/en.json",
  "i18n/zh-CN.json",
  "index.js",
  "index.css",
]) {
  if (!name.startsWith("index."))
    await copyFile("plugin/" + name, out + "/" + name);
  if (name === "README.md") {
    const terms = await readFile("../LICENSE", "utf8");
    if (
      !terms.startsWith("MIT License\n\nCopyright (c) 2026 aaqinghui\n") ||
      !terms.includes("THE SOFTWARE IS PROVIDED")
    )
      throw Error("Project notice missing");
    await writeFile(
      out + "/README.md",
      (await readFile("plugin/README.md", "utf8")) + "\n\n## 许可\n\n" + terms,
    );
  }
  files[name] = new Uint8Array(await readFile(out + "/" + name));
}
await writeFile(
  "package.zip",
  zipSync(files, {
    level: 9,
    mtime: new Date(2020, 0, 1),
    os: 3,
    attrs: 0o100644 << 16,
  }),
);
