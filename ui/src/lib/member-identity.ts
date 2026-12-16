// Single source for the member identity stored in the browser.
// Server-mode write APIs require this value in the X-Micro-Eval-Member header.
export const MEMBER_NAME_KEY = "micro-eval:member-name";

/**
 * Mirrors the server-side X-Micro-Eval-Member pattern
 * (ui/src/lib/server-validation.ts, which is server-only and cannot be
 * imported from client components). The client prompt validates with this
 * so an invalid stored name can be corrected before any request is made.
 */
export const MEMBER_NAME_RE = /^[a-zA-Z0-9._-]{1,64}$/;

export function getMemberName(): string {
  if (typeof window === "undefined") return "";
  return (window.localStorage.getItem(MEMBER_NAME_KEY) ?? "").trim();
}

export function setMemberName(name: string): void {
  if (typeof window === "undefined") return;
  const trimmed = name.trim();
  if (trimmed) window.localStorage.setItem(MEMBER_NAME_KEY, trimmed);
  else window.localStorage.removeItem(MEMBER_NAME_KEY);
  // The "storage" event only fires in other tabs, so notify same-tab
  // subscribers (useMemberName) explicitly.
  listeners.forEach((notify) => notify());
}

const listeners = new Set<() => void>();

/** useSyncExternalStore subscribe function for the stored member name. */
export function subscribeMemberName(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}
