import type { ReactNode } from "react";

export const metadata = { title: "Overview" };

export default function Layout({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
