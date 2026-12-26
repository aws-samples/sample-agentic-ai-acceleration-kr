"use client";

import { FileText, FileDown } from "lucide-react";
import React, { useEffect, useState } from "react";
import { cardShowsImage } from "@/app/components/filePreviewRenderer.mjs";
import { fetchArtifactFile, type ArtifactEvent } from "@/lib/artifacts";

/**
 * The picture an image file holds, under its card.
 *
 * Fetched rather than linked: the download route needs the caller's token, which
 * an `<img src>` cannot carry (the same reason as fetchBrowserScreenshot). The
 * object URL is revoked on unmount. A failed fetch or decode leaves the plain
 * card, which still opens the panel.
 */
function CardImage({
  artifactId,
  version,
  title,
}: {
  artifactId: string;
  version: number;
  title: string;
}) {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    fetchArtifactFile(artifactId, version)
      .then(({ blob }) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [artifactId, version]);

  if (!url) return null;
  return (
    <img
      src={url}
      alt={title}
      onError={() => setUrl(null)}
      className="mt-2 block max-h-80 w-auto max-w-full rounded-md border border-border bg-white"
    />
  );
}

export const ArtifactCard = React.memo<{
  artifact: ArtifactEvent;
  isActive: boolean;
  onOpen: (artifactId: string, version: number) => void;
}>(({ artifact, isActive, onOpen }) => {
  // Versions loaded from storage have no inline body, so fall back to its size.
  const size = artifact.content
    ? `${artifact.content.split("\n").length} lines`
    : artifact.sizeBytes
      ? `${artifact.sizeBytes.toLocaleString()} B`
      : null;

  const isFile = artifact.kind === "file";
  const Icon = isFile ? FileDown : FileText;
  // A file's own extension says more than the kind, which is always "file".
  const label = isFile
    ? (artifact.filename || artifact.title).split(".").pop()?.toUpperCase()
    : artifact.language || artifact.kind;

  return (
    <button
      type="button"
      onClick={() => onOpen(artifact.artifactId, artifact.version)}
      className={`flex w-full gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors ${
        // A card with a picture under its title keeps the icon beside the title.
        cardShowsImage(artifact) ? "items-start" : "items-center"
      } ${
        isActive
          ? "border-primary bg-primary-tint/50"
          : "border-border bg-card hover:bg-accent"
      }`}
    >
      <Icon className="h-5 w-5 flex-shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium">{artifact.title}</span>
        <span className="block truncate text-xs text-muted-foreground">
          {[label, `v${artifact.version}`, size]
            .filter(Boolean)
            .join(" · ")}
        </span>
        {cardShowsImage(artifact) && (
          <CardImage
            artifactId={artifact.artifactId}
            version={artifact.version}
            title={artifact.title}
          />
        )}
      </span>
    </button>
  );
});

ArtifactCard.displayName = "ArtifactCard";
