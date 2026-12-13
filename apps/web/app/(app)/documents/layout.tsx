import type { ReactNode } from "react";

export const metadata = { title: "Documents" };

export default function Layout({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
