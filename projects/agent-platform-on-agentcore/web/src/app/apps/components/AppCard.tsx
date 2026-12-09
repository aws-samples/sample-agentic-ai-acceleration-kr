"use client";

import { ExternalLink, Loader2, Settings2 } from "lucide-react";
import { Badge, StatusDot } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { type AppView } from "@/lib/apps";
import { cn } from "@/lib/utils";
import {
  audienceLabel,
  httpsUrl,
  statusInfo,
  stepLabel,
} from "../appsLogic.mjs";

/** Who can open the app, as a tag. Team names stay as the team's own name. */
export function VisibilityTag({ app }: { app: Pick<AppView, "visibility" | "team"> }) {
  const tone =
    app.visibility === "org" ? "success" : app.visibility === "team" ? "info" : "secondary";
  return (
    <Badge shape="tag" variant={tone}>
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

  return (
    <Card className={cn("flex flex-col gap-3 p-4")}>
      <div className="min-w-0">
        <p className="truncate text-sm font-semibold tracking-tight">{app.title}</p>
        <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
          {app.app_id}
        </p>
        <p className="mt-0.5 truncate text-xs text-muted-foreground">{app.owner_email}</p>
      </div>

      {app.description && (
        <p className="line-clamp-2 text-xs text-muted-foreground">{app.description}</p>
      )}

      <div className="mt-auto flex flex-wrap items-center gap-1">
        <VisibilityTag app={app} />
        <AppStatusChip app={app} />
        {app.status === "provisioning" && app.step && (
          <span className="text-xxs text-muted-foreground">{stepLabel(app.step)}</span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
        {live ? (
          <Button asChild variant="outline" size="sm">
            <a href={live} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="size-3.5" />
              열기
            </a>
          </Button>
        ) : (
          preview && (
            <Button asChild variant="outline" size="sm">
              <a href={preview} target="_blank" rel="noopener noreferrer">
                <ExternalLink className="size-3.5" />
                미리보기 열기
              </a>
            </Button>
          )
        )}
        {app.can_manage && (
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto"
            onClick={() => onManage(app)}
          >
            <Settings2 className="size-3.5" />
            관리
          </Button>
        )}
      </div>
    </Card>
  );
}
