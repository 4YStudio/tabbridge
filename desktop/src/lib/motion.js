/* Shared motion: WebKitGTK-safe (opacity fades, small transforms, no CSS transitions on large surfaces). */
export const reducedMotion =
  typeof window !== "undefined" &&
  window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;

const EASE_OUT = [0.22, 1, 0.36, 1];
const EASE_IN = [0.4, 0, 1, 1];
const still = () => ({ duration: 0 });

export const dialogTransition = reducedMotion
  ? still()
  : { type: "spring", stiffness: 420, damping: 30, mass: 0.85 };
export const dialogLeaveTransition = reducedMotion
  ? still()
  : { duration: 0.13, ease: EASE_IN };
export const dialogHidden = { opacity: 0, scale: 0.94, y: 14 };
export const dialogShown = { opacity: 1, scale: 1, y: 0 };

export const toastTransition = reducedMotion
  ? still()
  : { type: "spring", stiffness: 440, damping: 30, mass: 0.6 };
export const toastHidden = { opacity: 0, y: 12, scale: 0.94 };
export const toastShown = { opacity: 1, y: 0, scale: 1 };

export const rowTransition = reducedMotion ? still() : { duration: 0.16, ease: EASE_OUT };
export const rowHidden = { opacity: 0, y: -6 };
export const rowShown = { opacity: 1, y: 0 };
export function rowEnter(index = 0) {
  if (reducedMotion || index >= 30) {
    return { initial: false, animate: rowShown, transition: still() };
  }
  return {
    initial: rowHidden,
    animate: rowShown,
    transition: { ...rowTransition, delay: Math.min(index, 8) * 0.014 },
  };
}

export const viewTransition = reducedMotion ? still() : { duration: 0.18, ease: "easeOut" };
export const viewHidden = { opacity: 0 };
export const viewShown = { opacity: 1 };

const running = new WeakMap();
export function slideTo(el, from, to, duration = 0.3) {
  if (!el) return;
  running.get(el)?.cancel();
  el.style.transform = from;
  if (reducedMotion || duration <= 0) {
    el.style.transform = to;
    return;
  }
  const anim = el.animate([{ transform: from }, { transform: to }], {
    duration: duration * 1000,
    easing: "cubic-bezier(0.22, 1, 0.36, 1)",
    fill: "both",
  });
  running.set(el, anim);
  anim.onfinish = () => {
    el.style.transform = to;
  };
}
