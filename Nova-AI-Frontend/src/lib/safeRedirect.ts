// Only same-origin absolute paths; rejects "//host" and "/\host" open-redirect forms.
export function safeRedirect(path?: string): string {
  return typeof path === "string" && path.startsWith("/") && !path.startsWith("//") && !path.startsWith("/\\")
    ? path
    : "/";
}
