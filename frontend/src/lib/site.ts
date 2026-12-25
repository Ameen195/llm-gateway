"use client";

import { createContext, useContext } from "react";

/** Where links lead: to the sample pages, or to the same pages with live data. */
export const BaseContext = createContext<"" | "/admin">("");

export function useBase(): "" | "/admin" {
  return useContext(BaseContext);
}
