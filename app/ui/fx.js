// Animasi UI, dipisah dari logika app.
// - Lenis: scroll halus, hanya mouse/trackpad, berhenti selama dialog terbuka.
// - GSAP + ScrollTrigger: angka menghitung naik, kartu muncul pelan sekali, progress bar terisi.
// - Motion: penanda aktif yang bergeser (sidebar, tab), toast dan dialog keluar-masuk.
// Semua mati kalau Windows minta "kurangi animasi". Kalau library gagal dimuat, UI tetap jalan tanpa animasi.
const fx = (() => {
  const { gsap, ScrollTrigger, Lenis, Motion } = window;
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const SPRING = { type: "spring", stiffness: 520, damping: 42, mass: 0.7 };
  const EASE = "power3.out";
  const hasGsap = !!(gsap && ScrollTrigger);
  if (hasGsap) gsap.registerPlugin(ScrollTrigger);
  let lenis = null;

  function initScroll() {
    if (!Lenis || !hasGsap || reduced() || !matchMedia("(pointer: fine)").matches) return;
    lenis = new Lenis({ autoRaf: false, lerp: 0.14, smoothWheel: true, syncTouch: false });
    lenis.on("scroll", ScrollTrigger.update);
    gsap.ticker.add((t) => lenis.raf(t * 1000));
    gsap.ticker.lagSmoothing(0);
    // isi halaman berubah (project dimuat, tab ganti): ScrollTrigger mengukur ulang, paling sering sekali per frame
    let frame = 0;
    new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => ScrollTrigger.refresh());
    }).observe(document.body);
  }

  /** Dialog terbuka: halaman di belakang tidak ikut ter-scroll. */
  function lock(on) {
    if (lenis) on ? lenis.stop() : lenis.start();
  }

  /** Pindah halaman: mulai dari atas. */
  function toTop() {
    if (lenis) lenis.scrollTo(0, { immediate: true, force: true });
    else window.scrollTo(0, 0);
    if (hasGsap) ScrollTrigger.refresh();
  }

  /** Kartu fade + naik sedikit saat pertama masuk layar, hanya sekali per elemen. */
  function reveal(els) {
    const fresh = [...els].filter((el) => !el.dataset.revealed && el.offsetParent !== null);
    fresh.forEach((el) => (el.dataset.revealed = "1"));
    if (!fresh.length || !hasGsap || reduced()) return;
    const show = (els) => gsap.to(els, { opacity: 1, y: 0, duration: 0.45, ease: EASE, stagger: 0.05, overwrite: true });
    // yang sudah terlihat langsung muncul; ScrollTrigger hanya untuk yang masih di bawah layar
    const fold = window.innerHeight * 0.96;
    const now = fresh.filter((el) => el.getBoundingClientRect().top < fold);
    const later = fresh.filter((el) => !now.includes(el));
    gsap.set(fresh, { opacity: 0, y: 14 });
    if (now.length) show(now);
    if (later.length) ScrollTrigger.batch(later, { once: true, start: "top 96%", onEnter: show });
  }

  /** Angka menghitung naik dari 0 saat pertama tampil, setelah itu langsung nilai baru. */
  function count(el, value, format = (n) => String(Math.round(n))) {
    if (!hasGsap || reduced() || el.dataset.counted) {
      el.textContent = format(value);
      return;
    }
    el.dataset.counted = "1";
    const p = { v: 0 };
    el.textContent = format(0);
    gsap.to(p, {
      v: value, duration: 0.8, ease: "power2.out", delay: 0.1,
      onUpdate: () => (el.textContent = format(p.v)),
      onComplete: () => (el.textContent = format(value)),
    });
  }

  /** Isi progress bar (scaleX, 0..1). */
  function bar(el, frac) {
    const v = Math.max(0, Math.min(1, frac));
    if (!hasGsap || reduced()) {
      el.style.transform = `scaleX(${v})`;
      return;
    }
    gsap.to(el, { scaleX: v, duration: 0.6, ease: EASE, overwrite: true });
  }

  /** Penanda aktif bergeser ke `target` (posisi relatif terhadap `box`). axis "y" untuk sidebar, "x" untuk tab. */
  function slide(ind, target, box, axis = "y") {
    if (!target) {
      ind.style.opacity = "0";
      return;
    }
    const b = box.getBoundingClientRect(), t = target.getBoundingClientRect();
    const to = axis === "y"
      ? { y: t.top - b.top - box.clientTop + box.scrollTop, height: t.height, opacity: 1 }
      : { x: t.left - b.left - box.clientLeft, width: t.width, opacity: 1 };
    const first = ind.style.opacity !== "1";
    if (!Motion || reduced() || first) {
      ind.style.opacity = "1";
      ind.style.transform = axis === "y" ? `translateY(${to.y}px)` : `translateX(${to.x}px)`;
      ind.style[axis === "y" ? "height" : "width"] = `${axis === "y" ? to.height : to.width}px`;
      return;
    }
    Motion.animate(ind, to, SPRING);
  }

  /** Muncul: fade + naik (toast) atau fade + membesar sedikit (dialog). */
  function enter(el, kind = "toast") {
    el.hidden = false;
    if (!Motion || reduced()) return;
    const from = kind === "dialog" ? { opacity: [0, 1], scale: [0.97, 1] } : { opacity: [0, 1], y: [12, 0] };
    Motion.animate(el, from, kind === "dialog" ? { duration: 0.18, ease: [0.22, 1, 0.36, 1] } : SPRING);
  }

  /** Hilang dengan animasi, lalu hidden. */
  function leave(el, kind = "toast") {
    if (!Motion || reduced() || el.hidden) {
      el.hidden = true;
      return Promise.resolve();
    }
    const to = kind === "dialog" ? { opacity: 0, scale: 0.98 } : { opacity: 0, y: 8 };
    return Promise.resolve(Motion.animate(el, to, { duration: 0.15 })).then(() => {
      el.hidden = true;
      el.style.opacity = "";
      el.style.transform = "";
    });
  }

  /** Preview caption: masuk miring lalu lurus, sama seperti animasi di video. */
  function tilt(el) {
    if (!Motion || reduced()) return;
    Motion.animate(el, { rotate: [5, 0], scale: [1.06, 1] }, { duration: 0.22, ease: [0.22, 1, 0.36, 1] });
  }

  return { initScroll, lock, toTop, reveal, count, bar, slide, enter, leave, tilt, reduced };
})();
