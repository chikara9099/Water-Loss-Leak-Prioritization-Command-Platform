// Dark ("midnight") and light ("daylight") themes. The palettes are CSS variables in styles.css;
// this only picks one, remembers it, and lets canvas code (the map) read the current colours.
export type Theme = "dark" | "light";
const KEY = "nrw-theme";

export function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch { /* private mode */ }
  return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

export function applyTheme(t: Theme) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem(KEY, t); } catch { /* ignore */ }
}

/** a CSS variable's current value, for libraries that paint on canvas */
export const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
