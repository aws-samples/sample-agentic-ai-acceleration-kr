"use client";

import { BuildingComplex } from "lucide-react";
import { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { PageBody, PageHeader } from "@/app/components/PageHeader";
import { useRequireRole } from "@/app/components/AppShell";
import { OrgDirectory } from "./components/OrgDirectory";
import { viewFromParams } from "./orgTable.mjs";

/**
 * Organization: teams (provisioned for real) and the people in them (the pool,
 * live; Entra as of last login) in one directory, with the org-wide default
 * limit and what admins did here as two more entries of the same rail.
 * Admin-only; `?team=` / `?view=` pick in the directory, and the old page tabs
 * (`?tab=users`, `?tab=audit`) still land where they did.
 */
function OrgPageInner() {
  const params = useSearchParams();
  return (
    <>
      <PageHeader icon={BuildingComplex} title="조직" hint="팀과 사용자를 관리합니다." />
      <PageBody>
        <div className="mx-auto flex w-full max-w-6xl flex-col gap-4">
          <OrgDirectory initial={viewFromParams(new URLSearchParams(params.toString()))} />
        </div>
      </PageBody>
    </>
  );
}

export default function OrgPage() {
  const { allowed, role } = useRequireRole(["admin"]);
  const router = useRouter();
  useEffect(() => { if (role != null && !allowed) router.replace("/"); }, [allowed, role, router]);
  if (!allowed) return <div className="flex flex-1 items-center justify-center"><p className="text-sm text-muted-foreground">접근 권한이 없습니다.</p></div>;
  return (
    <Suspense fallback={<div className="flex flex-1 items-center justify-center"><p className="text-sm text-muted-foreground">불러오는 중…</p></div>}>
      <OrgPageInner />
    </Suspense>
  );
}
