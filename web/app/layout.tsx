import type { ReactNode } from "react";
import "./globals.css";

export const metadata = { title: "Approval desk" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
