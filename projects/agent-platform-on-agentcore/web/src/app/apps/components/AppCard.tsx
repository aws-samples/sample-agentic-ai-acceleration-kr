"use client";

import { useEffect, useState } from "react";
import { ExternalLink, Lock, Settings2, Users, BuildingComplex, LoaderCircle } from "lucide-react";
import { Badge, StatusDot } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { fetchAppThumbnail, type AppView } from "@/lib/apps";
import {
  audienceLabel,
  httpsUrl,
  placeholderArt,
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
        <LoaderCircle className="size-3 animate-spin" />
      ) : (
        <StatusDot variant={tone} />
      )}
      {label}
    </Badge>
  );
}

/**
 * The app's first screen, as the platform photographed it after deploying it.
 * Until there is one (or when taking it failed), the title's first letter on
 * the app's own colour, so cards still differ at a glance.
 */
function AppThumbnail({ app }: { app: AppView }) {
  const version = app.thumbnail_version;
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    if (version == null) {
      setSrc(null);
      return;
    }
    let url: string | null = null;
    let live = true;
    fetchAppThumbnail(app.app_id, version).then((next) => {
      if (live) setSrc((url = next));
      else if (next) URL.revokeObjectURL(next);
    });
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [app.app_id, version]);

  if (src) {
    return (
      <img
        src={src}
        alt=""
        className="size-full object-cover object-top"
        draggable={false}
      />
    );
  }
  const { letter, hue } = placeholderArt(app.app_id, app.title);
  return (
    <div
      className="flex size-full items-center justify-center"
      style={{ backgroundColor: `hsl(${hue} 55% 55% / 0.12)` }}
    >
      <span
        className="text-4xl font-semibold tracking-tight"
        style={{ color: `hsl(${hue} 45% 50%)` }}
      >
        {letter}
      </span>
    </div>
  );
}

/**
 * One app in the listing. Links open in a new tab and only when the address is
 * https; the app is never framed inside the platform.
 *
 * The picture says what the app is; under it the name, status and what it
 * does; who can open it and the actions sit in a footer strip. The id and the
 * publisher's address are left to the manage sheet — picking an app to open
 * turns on neither.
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
  const AudienceIcon = app.visibility === "org" ? BuildingComplex : app.visibility === "team" ? Users : Lock;

  const picture = (
    <div className="aspect-video overflow-hidden border-b border-border/70 bg-muted/40">
      <AppThumbnail app={app} />
    </div>
  );

  return (
    <Card className="flex flex-col overflow-hidden">
      {href ? (
        // The same address as the 열기 button, kept out of the tab order so
        // keyboard users meet one link per app.
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          tabIndex={-1}
          aria-hidden
          className="block transition-opacity duration-150 hover:opacity-90"
        >
          {picture}
        </a>
      ) : (
        picture
      )}

      <div className="flex flex-1 flex-col gap-1.5 px-5 pb-4 pt-4">
        <div className="flex items-center gap-2">
          <div className="min-w-0 flex-1 truncate text-base font-semibold tracking-tight">
            {app.title}
          </div>
          <AppStatusChip app={app} />
        </div>

        {app.description ? (
          <div className="line-clamp-2 text-sm leading-relaxed text-foreground/75">{app.description}</div>
        ) : (
          <div className="text-sm text-muted-foreground">설명 없음</div>
        )}

        {app.status === "provisioning" && app.step && (
          <div className="text-xxs text-muted-foreground">{stepLabel(app.step)}</div>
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
