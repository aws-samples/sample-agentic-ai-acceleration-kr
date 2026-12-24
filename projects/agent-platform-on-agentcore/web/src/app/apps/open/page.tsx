"use client";

import { TriangleExclamationPoint } from "lucide-react";
import { useEffect, useState } from "react";
import Link from "next/link";
import { LoadingState, Notice, PageBody } from "@/app/components/PageHeader";
import { openApp } from "@/lib/apps";
import { gateUrl, openTarget } from "../appsLogic.mjs";

/**
 * Where a hosted app sends a browser that has no pass for it. This page runs
 * inside the platform's session: it asks the server whether the signed-in person
 * may open that app and, if so, goes to the address the server answers with,
 * which sets the app's cookies and lands on the page that was asked for.
 */
export default function OpenAppPage() {
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    const target = openTarget(window.location.search);
    if (!target) {
      setProblem("열 앱이 지정되지 않았습니다.");
      return;
    }
    let cancelled = false;
    openApp(target.host, target.path, target.nonce)
      .then(({ url }) => {
        if (cancelled) return;
        const next = gateUrl(url, target.host);
        if (next) window.location.replace(next);
        else setProblem("앱을 열지 못했습니다.");
      })
      .catch((e) => {
        if (!cancelled) setProblem(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <PageBody>
      {problem ? (
        <div className="grid gap-3">
          <Notice tone="error" icon={TriangleExclamationPoint}>
            {problem}
          </Notice>
          <Link href="/apps" className="text-sm text-primary hover:underline">
            앱 목록으로
          </Link>
        </div>
      ) : (
        <LoadingState label="앱을 여는 중…" />
      )}
    </PageBody>
  );
}
