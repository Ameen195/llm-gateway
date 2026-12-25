import type { ReactNode } from "react";
import { Header, type PageName } from "./header";

export function Shell({ current, children }: { current: PageName; children: ReactNode }) {
  return (
    <>
      <Header current={current} />
      <main id="content" tabIndex={-1} className="outline-none">
        {children}
      </main>
    </>
  );
}
