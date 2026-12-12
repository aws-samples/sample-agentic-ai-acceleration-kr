"use client";

import { AppWindow, Building2, ExternalLink, Loader2, Lock, Settings2, Users } from "lucide-react";
import { Badge, StatusDot } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { type AppView } from "@/lib/apps";
import {
  audienceLabel,
  httpsUrl,
  statusInfo,
  stepLabel,
} from "../appsLogic.mjs";

/** Who can open the app, as a tag. Team names stay as the team's own name. */
export function VisibilityTag({ app }: { app: Pick<AppView, "visibility" | "team"> }) {
  // Neutral on purpose: who can open an app is not a state, and a green "조직
  // 전체" beside the green "사용 가능" chip read as a second verdict.
  return (
    <Badge shape="tag" variant="secondary">
      {audienceLabel(app.visibility, app.team)}
    </Badge>
  );
}

export function AppStatusChip({ app }: { app: AppView }) {
  const { label, tone } = statusInfo(app.status);
  const provisioning = app.status === "provisioning";
  return (
    <Badge shape="chip" variant={tone} title={app.status}>
      {provisioning ? (
        <Loader2 className="size-3 animate-spin" />
      ) : (
        <StatusDot variant={tone} />
      )}
      {label}
    </Badge>
  );
}

/**
 * One app in the listing. Links open in a new tab and only when the address is
 * https; the app is never framed inside the platform.
 *
 * Laid out like a registry card: what the app is (name, status, what it does)
 * carries the card; who can open it and the actions sit in a footer strip.
 * The publisher's address is left to the manage sheet — picking an app to
 * open never turns on who uploaded it.
 */
export function AppCard({
  app,
  onManage,
}: {
  app: AppView;
  onManage: (app: AppView) => void;
}) {
  const live = httpsUrl(app.url);
  const preview = app.can_manage ? httpsUrl(app.preview_url ?? "") : "";
  const href = live || preview;
  const AudienceIcon = app.visibility === "org" ? Building2 : app.visibility === "team" ? Users : Lock;

  return (
    <Card className="flex flex-col overflow-hidden">
      <div className="flex flex-1 flex-col gap-2 px-5 pb-4 pt-5">
        <div className="flex items-start gap-3">
          <span
            aria-hidden
            className="flex size-9 shrink-0 items-center justify-center rounded-md border border-border bg-muted/50 text-muted-foreground"
          >
            <AppWindow className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <p className="min-w-0 flex-1 truncate text-base font-semibold tracking-tight">
                {app.title}
              </p>
              <AppStatusChip app={app} />
            </div>
            <p className="mt-0.5 truncate text-xxs text-muted-foreground">{app.app_id}</p>
          </div>
        </div>

        {app.description ? (
          <p className="line-clamp-2 text-sm leading-relaxed text-foreground/75">{app.description}</p>
        ) : (
          <p className="text-sm text-muted-foreground">설명 없음</p>
        )}

        {app.status === "provisioning" && app.step && (
          <p className="text-xxs text-muted-foreground">{stepLabel(app.step)}</p>
        )}
      </div>

      <div className="flex min-h-12 items-center gap-2 border-t border-border/70 px-5 py-2.5">
        <span className="flex min-w-0 flex-1 items-center gap-1.5 text-xs text-muted-foreground">
          <AudienceIcon className="size-3.5 shrink-0" />
          <span className="truncate">{audienceLabel(app.visibility, app.team)}</span>
        </span>
        {app.can_manage && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`${app.title} 관리`}
            title="관리"
            onClick={() => onManage(app)}
          >
            <Settings2 className="size-3.5" />
          </Button>
        )}
        {href && (
          <Button asChild variant="outline" size="sm">
            <a href={href} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="size-3.5" />
              {live ? "열기" : "미리보기"}
            </a>
          </Button>
        )}
      </div>
    </Card>
  );
}
