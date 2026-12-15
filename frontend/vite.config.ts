import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin, type ResolvedConfig } from "vite";

const PDFJS_DIRS = ["wasm", "cmaps", "standard_fonts", "iccs"] as const;
const FRONTEND_DIR = path.dirname(fileURLToPath(import.meta.url));
const PDFJS_ROOT = path.resolve(FRONTEND_DIR, "node_modules/pdfjs-dist");

function mimeTypeFor(filePath: string): string {
  const ext = path.extname(filePath).toLowerCase();
  if (ext === ".wasm") return "application/wasm";
  if (ext === ".js" || ext === ".mjs") return "application/javascript; charset=utf-8";
  if (ext === ".json") return "application/json; charset=utf-8";
  return "application/octet-stream";
}

function pdfjsRuntimeAssets(): Plugin {
  let resolvedConfig: ResolvedConfig | null = null;
  return {
    name: "scholium-pdfjs-runtime-assets",
    configResolved(config) {
      resolvedConfig = config;
    },
    configureServer(server) {
      server.middlewares.use("/pdfjs", (req, res, next) => {
        if (!req.url || (req.method !== "GET" && req.method !== "HEAD")) {
          next();
          return;
        }
        const pathname = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
        const rel = pathname.replace(/^\/+/, "");
        const [subdir, ...rest] = rel.split("/");
        if (!PDFJS_DIRS.includes(subdir as (typeof PDFJS_DIRS)[number]) || rest.length === 0) {
          next();
          return;
        }
        const dirRoot = path.resolve(PDFJS_ROOT, subdir);
        const target = path.resolve(dirRoot, ...rest);
        if (target !== dirRoot && !target.startsWith(dirRoot + path.sep)) {
          res.statusCode = 403;
          res.end("Forbidden");
          return;
        }
        if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
          next();
          return;
        }
        res.setHeader("Content-Type", mimeTypeFor(target));
        res.setHeader("Cache-Control", "public, max-age=3600");
        if (req.method === "HEAD") {
          res.end();
          return;
        }
        fs.createReadStream(target).pipe(res);
      });
    },
    writeBundle(options) {
      const outDir = options.dir ?? resolvedConfig?.build.outDir ?? path.resolve(FRONTEND_DIR, "dist");
      for (const subdir of PDFJS_DIRS) {
        const src = path.resolve(PDFJS_ROOT, subdir);
        if (!fs.existsSync(src)) continue;
        const dst = path.resolve(outDir, "pdfjs", subdir);
        fs.cpSync(src, dst, { recursive: true, dereference: true });
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), pdfjsRuntimeAssets()],
  server: {
    host: "127.0.0.1",
    port: 5178,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:" + (process.env.SCHOLIUM_PORT || "8420"),
        changeOrigin: true,
      },
    },
  },
});
