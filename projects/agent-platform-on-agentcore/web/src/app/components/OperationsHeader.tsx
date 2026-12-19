"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChartColumn } from "lucide-react";
import { PageHeader } from "./PageHeader";
import { OPERATIONS_SECTIONS } from "@/lib/navigation";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

export function OperationsHeader({ actions }: { actions?: ReactNode }) {
  const pathname = usePathname();
  const { role } = useAuth();

  return (
    <>
      <PageHeader icon={ChartColumn} title="운영" actions={actions} />
      {role === "admin" && (
        <nav aria-label="운영 메뉴" className="flex shrink-0 gap-6 border-b border-border px-6 lg:px-8">
          {OPERATIONS_SECTIONS.map(({ href, label }) => (
            <Link
              key={href}
              href={href}
              aria-current={pathname === href ? "page" : undefined}
              className={cn(
                "border-b-2 py-2.5 text-sm focus-visible:outline-ring",
                pathname === href
                  ? "border-primary font-semibold text-foreground"
                  : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              {label}
            </Link>
          ))}
        </nav>
      )}
    </>
  );
}
