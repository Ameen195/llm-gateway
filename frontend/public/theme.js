// Runs before the page is drawn, so that a saved choice does not flash the other colours first.
try {
  const theme = localStorage.getItem("theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // Storage is switched off. The page then follows the system.
}
