"use client";

import { LoaderCircle } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { addAppVersion, type AppView } from "@/lib/apps";
import type { AppPreset } from "./CreateAppDialog";

interface NewVersionDialogProps {
  /** The app this conversation's page was published as before. */
  target: { app: AppView; preset: AppPreset } | null;
  onClose: () => void;
  onAdded: (app: AppView) => void;
  onCreateInstead: (preset: AppPreset) => void;
}

/** Publishing again from the same conversation: a new version, or another app. */
export function NewVersionDialog({ target, onClose, onAdded, onCreateInstead }: NewVersionDialogProps) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const close = () => {
    setError(null);
    onClose();
  };

  const add = async () => {
    if (!target) return;
    setSaving(true);
    setError(null);
    try {
      const app = await addAppVersion(target.app.app_id, target.preset.file, target.preset.source);
      close();
      onAdded(app);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={target !== null} onOpenChange={(open) => !open && !saving && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>&quot;{target?.app.title}&quot; 새 버전 올리기</DialogTitle>
          <DialogDescription>
            미리보기에 먼저 올라가고, 공개본은 앱 화면에서 바꿀 때까지 그대로입니다.
          </DialogDescription>
        </DialogHeader>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <DialogFooter>
          <Button
            variant="outline"
            disabled={saving}
            onClick={() => {
              if (!target) return;
              const { preset } = target;
              close();
              onCreateInstead(preset);
            }}
          >
            다른 앱으로 올리기
          </Button>
          <Button disabled={saving} onClick={add}>
            {saving && <LoaderCircle className="size-4 animate-spin" />}
            새 버전 올리기
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
