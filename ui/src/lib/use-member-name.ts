"use client";

import { useSyncExternalStore } from "react";
import { getMemberName, subscribeMemberName } from "./member-identity";

// The server snapshot is "" so the hydration render matches the server HTML;
// React re-reads the stored name right after hydration. Updates from
// setMemberName (same tab) and the "storage" event (other tabs) re-render
// every subscriber.
function getServerSnapshot(): string {
  return "";
}

/** Stored member name, safe to render during SSR hydration. */
export function useMemberName(): string {
  return useSyncExternalStore(subscribeMemberName, getMemberName, getServerSnapshot);
}
