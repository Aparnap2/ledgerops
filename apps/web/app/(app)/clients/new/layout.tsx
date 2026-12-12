import type { ReactNode } from "react";

export const metadata = { title: "New client" };

export default function Layout({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
