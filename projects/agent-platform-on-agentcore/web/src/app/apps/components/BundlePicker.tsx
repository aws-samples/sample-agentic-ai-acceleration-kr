"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Upload, TriangleExclamationPoint, FileText, LoaderCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Notice } from "@/app/components/PageHeader";
import {
  MAX_BUNDLE_BYTES,
  validateBundle,
  type BundleReport,
} from "@/lib/apps";
import { cn } from "@/lib/utils";
import {
  BUNDLE_ACCEPT,
  fileProblem,
  formatBytes,
  reportBlocks,
} from "../appsLogic.mjs";

export interface BundleSelection {
  file: File;
  report: BundleReport;
}

/**
 * Picks a bundle and asks the server what it would do with it, before anything
 * is stored. The parent decides whether to submit from `selection` and
 * `reportBlocks()`; this component only reports what it found.
 *
 * Each pick gets a token so a slow answer for an earlier file cannot overwrite
 * the report for the file on screen.
 */
export function BundlePicker({
  selection,
  onSelect,
  disabled,
  preset,
}: {
  selection: BundleSelection | null;
  onSelect: (next: BundleSelection | null) => void;
  disabled?: boolean;
  preset?: File;
}) {
  const input = useRef<HTMLInputElement>(null);
  const pick = useRef(0);
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const choose = useCallback(async (file: File) => {
    const token = ++pick.current;
    setProblem(null);
    const refusal = fileProblem(file, MAX_BUNDLE_BYTES);
    if (refusal) {
      setChecking(false);
      setProblem(refusal);
      onSelect(null);
      return;
    }
    setChecking(true);
    onSelect(null);
    try {
      const report = await validateBundle(file);
      if (token === pick.current) onSelect({ file, report });
    } catch (e) {
      if (token !== pick.current) return;
      setProblem(e instanceof Error ? e.message : String(e));
      onSelect(null);
    } finally {
      if (token === pick.current) setChecking(false);
    }
  }, [onSelect]);

  useEffect(() => {
    if (preset) void choose(preset);
    return () => { pick.current += 1; };
  }, [preset, choose]);

  const report = selection?.report ?? null;

  return (
    <div className="grid gap-2">
      <input
        ref={input}
        type="file"
        className="hidden"
        accept={BUNDLE_ACCEPT}
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void choose(file);
          // Clear the input so picking the same file again still fires onChange.
          e.target.value = "";
        }}
      />
      <div className="flex items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={disabled || checking}
          onClick={() => input.current?.click()}
        >
          {checking ? (
            <LoaderCircle className="size-3.5 animate-spin" />
          ) : (
            <Upload className="size-3.5" />
          )}
          파일 선택
        </Button>
        {selection && (
          <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
            <FileText className="size-3.5 shrink-0" />
            <span className="truncate">{selection.file.name}</span>
          </span>
        )}
      </div>

      {problem && (
        <Notice tone="error" icon={TriangleExclamationPoint}>
          {problem}
        </Notice>
      )}

      {report && <ReportView report={report} />}
    </div>
  );
}

/** What the server found in the bundle: refusals, warnings, and facts. */
export function ReportView({ report }: { report: BundleReport }) {
  const blocked = reportBlocks(report);
  return (
    <div
      className={cn(
        "grid gap-2 rounded-md border p-3 text-xs",
        blocked ? "border-destructive/30 bg-destructive/[0.04]" : "bg-muted/30"
      )}
    >
      <p className="text-muted-foreground">
        파일 {report.files}개 · {formatBytes(report.size)} · HTML {report.html_files}개
        {report.wrapper_stripped ? ` · 최상위 폴더 '${report.wrapper_stripped}'를 벗겨 저장합니다` : ""}
      </p>

      {report.errors.length > 0 && (
        <ul className="grid gap-1 text-destructive">
          {report.errors.map((message, i) => (
            <li key={i} className="whitespace-pre-wrap">
              {message}
            </li>
          ))}
        </ul>
      )}

      {report.warnings.length > 0 && (
        <ul className="grid gap-1 text-warning">
          {report.warnings.map((message, i) => (
            <li key={i} className="whitespace-pre-wrap">
              {message}
            </li>
          ))}
        </ul>
      )}

      {report.external_refs.length > 0 && (
        <div className="grid gap-1">
          <p className="text-muted-foreground">
            외부 주소의 리소스는 보안 정책 때문에 로드되지 않습니다.
          </p>
          <ul className="grid gap-0.5 font-mono text-xxs text-muted-foreground">
            {report.external_refs.map((ref, i) => (
              // Shown as text, never as links: these come from the bundle.
              <li key={i} className="break-all">
                {ref}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
