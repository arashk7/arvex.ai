export function watchWorkbenchTheme(parentOrigin, applyTheme) {
  if (!parentOrigin || window.parent === window) return;
  function receive(event) {
    if (event.source !== window.parent || event.origin !== parentOrigin || event.data?.type !== "arvex-workbench-theme") return;
    const theme = event.data.theme;
    if (theme === "light" || theme === "dark") applyTheme(theme);
  }
  window.addEventListener("message", receive);
  return () => window.removeEventListener("message", receive);
}
