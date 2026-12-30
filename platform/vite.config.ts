import { defineConfig, type Plugin } from "vite";
import vue from "@vitejs/plugin-vue";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";

// Record the actual module graph, not the entire build machine's node_modules.
function uiNotices(): Plugin {
  return {
    name: "lantern-ui-notices",
    apply: "build",
    generateBundle(_, bundle) {
      const included = new Set<string>();
      for (const chunk of Object.values(bundle)) {
        if (chunk.type !== "chunk") continue;
        for (const id of Object.keys(chunk.modules)) {
          const match = id
            .replaceAll("\\", "/")
            .match(/.*\/node_modules\/((?:@[^/]+\/)?[^/]+)\//);
          if (match) included.add(match[1]);
        }
      }
      if (!included.has("vue") && !included.has("@vue/runtime-dom"))
        throw Error("missing runtime inventory");
      const sections: string[] = [];
      const records = [...included].sort().map((name) => {
        const dir = "node_modules/" + name;
        const metadata = JSON.parse(
          readFileSync(dir + "/package.json", "utf8"),
        );
        const license = readFileSync(dir + "/LICENSE", "utf8");
        if (!metadata.license || !license.trim())
          throw Error("No license for " + name);
        sections.push(
          name +
            " " +
            metadata.version +
            " · https://www.npmjs.com/package/" +
            name +
            "/v/" +
            metadata.version +
            "\n\n" +
            license,
        );
        return {
          name,
          version: metadata.version,
          terms: metadata.license,
          sha256: createHash("sha256").update(license).digest("hex"),
        };
      });
      mkdirSync("artifacts", { recursive: true });
      writeFileSync(
        "artifacts/ui-modules.json",
        JSON.stringify(records, null, 2) + "\n",
      );
      const notice =
        "灯台管理前端 · 自有部分\n\n" +
        readFileSync("LICENSE", "utf8") +
        "\n随包运行时组件声明\n\n" +
        sections.join("\n\n");
      this.emitFile({
        type: "asset",
        fileName: "NOTICE-ui.txt",
        source: notice,
      });
      writeFileSync("artifacts/NOTICE-ui.txt", notice);
    },
  };
}
export default defineConfig({
  root: "admin",
  base: "/admin/",
  plugins: [vue(), uiNotices()],
  build: { outDir: "../dist/admin", emptyOutDir: true },
});
