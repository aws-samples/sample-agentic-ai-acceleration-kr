"use client";

import { LoaderCircle } from "lucide-react";
import { useCallback, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { createApp, type AppView, type ArtifactRef } from "@/lib/apps";
import { BundlePicker, type BundleSelection } from "./BundlePicker";
import { addressHint, appIdProblem, reportBlocks } from "../appsLogic.mjs";

/**
 * Upload a new app. The file is checked as soon as it is chosen, so the form can
 * say what would be refused before the upload starts; creating stores it and
 * hands the rest of the work to the server.
 *
 * `preset` is a file handed in by the caller (an artifact from a conversation)
 * together with where it came from. The source is sent only while that file is
 * still the one chosen: picking another file makes it an ordinary upload.
 */
export interface AppPreset {
  file: File;
  source: ArtifactRef;
}

export function CreateAppDialog({
  open,
  onOpenChange,
  onCreated,
  preset,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (app: AppView) => void;
  preset?: AppPreset;
}) {
  const [appId, setAppId] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [selection, setSelection] = useState<BundleSelection | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const nameProblem = appId ? appIdProblem(appId) : null;
  const canSubmit =
    !saving &&
    appIdProblem(appId) === null &&
    title.trim().length > 0 &&
    selection !== null &&
    !reportBlocks(selection.report);

  // AI-made pages usually name themselves; fill in only what is still empty.
  const choose = useCallback((next: BundleSelection | null) => {
    setSelection(next);
    if (!next?.report.ok) return;
    const { page_title, page_description } = next.report;
    if (page_title) setTitle((current) => current.trim() ? current : page_title);
    if (page_description) setDescription((current) => current.trim() ? current : page_description);
  }, []);

  const reset = () => {
    setAppId("");
    setTitle("");
    setDescription("");
    setSelection(null);
    setError(null);
  };

  const submit = async () => {
    if (!selection) return;
    setSaving(true);
    setError(null);
    try {
      const app = await createApp({
        appId,
        title: title.trim(),
        description: description.trim(),
        file: selection.file,
        source: preset && selection.file === preset.file ? preset.source : undefined,
      });
      reset();
      onOpenChange(false);
      onCreated(app);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !saving) reset();
        if (!saving) onOpenChange(next);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>앱 올리기</DialogTitle>
          <DialogDescription>
            올린 직후에는 본인과 관리자만 열 수 있습니다.
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-4">
          <div className="grid gap-2">
            <Label htmlFor="app-id">이름</Label>
            <Input
              id="app-id"
              value={appId}
              onChange={(e) => setAppId(e.target.value)}
              placeholder="sales-dashboard"
              autoComplete="off"
              spellCheck={false}
              aria-invalid={nameProblem ? true : undefined}
            />
            <p
              className={
                nameProblem ? "text-xs text-destructive" : "text-xs text-muted-foreground"
              }
            >
              {nameProblem ?? addressHint(appId)}
            </p>
          </div>

          <div className="grid gap-2">
            <Label htmlFor="app-title">제목</Label>
            <Input
              id="app-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>

          <div className="grid gap-2">
            <Label htmlFor="app-description">설명</Label>
            <Input
              id="app-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>

          <div className="grid gap-2">
            <Label>파일</Label>
            <BundlePicker
              selection={selection}
              onSelect={choose}
              disabled={saving}
              preset={open ? preset?.file : undefined}
            />
          </div>

          {error && <p className="text-sm text-destructive">{error}</p>}
        </div>

        <DialogFooter>
          <Button
            variant="outline"
            disabled={saving}
            onClick={() => { reset(); onOpenChange(false); }}
          >
            취소
          </Button>
          <Button disabled={!canSubmit} onClick={submit}>
            {saving && <LoaderCircle className="size-4 animate-spin" />}
            올리기
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
