import { useEffect, useState } from "react";

export type Theme = "light" | "dark";
const KEY = "lexgraph.theme";

function initial(): Theme {
  const saved = window.localStorage.getItem(KEY);
  if (saved === "light" || saved === "dark") return saved;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** Light or dark mode: the saved choice, else the system preference. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(initial);
  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    window.localStorage.setItem(KEY, theme);
  }, [theme]);
  return [
    theme,
    () => {
      setTheme((t) => (t === "dark" ? "light" : "dark"));
    },
  ];
}
