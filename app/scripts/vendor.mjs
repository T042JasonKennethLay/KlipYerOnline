// Salin library animasi dari node_modules ke ui/vendor (UI tanpa bundler, dimuat lewat <script>).
// Jalankan setelah `npm install` kalau versi gsap/lenis/motion di package.json dinaikkan: npm run vendor
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const app = join(dirname(fileURLToPath(import.meta.url)), "..");
const out = join(app, "ui", "vendor");
const files = [
  "gsap/dist/gsap.min.js",
  "gsap/dist/ScrollTrigger.min.js",
  "lenis/dist/lenis.min.js",
  "lenis/dist/lenis.css",
  "motion/dist/motion.js",
];
mkdirSync(out, { recursive: true });
for (const f of files) {
  copyFileSync(join(app, "node_modules", f), join(out, f.split("/").pop()));
  console.log("vendor:", f);
}
