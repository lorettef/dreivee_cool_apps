"use client";

import { createContext, useContext, useState, type ReactNode } from "react";

const AvatarArrival = createContext({ landed: false, land: () => {} });

export function PresentationAvatar({ children }: { children: ReactNode }) {
  const [landed, setLanded] = useState(false);
  return <AvatarArrival value={{ landed, land: () => setLanded(true) }}>{children}</AvatarArrival>;
}

export function useAvatarArrival() {
  return useContext(AvatarArrival);
}
