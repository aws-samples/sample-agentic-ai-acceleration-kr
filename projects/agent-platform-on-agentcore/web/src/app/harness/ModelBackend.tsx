"use client";

/**
 * Where a harness's model runs: Amazon Bedrock, or an LLM endpoint an admin
 * registered (a LiteLLM proxy or an OpenAI-compatible LLM gateway).
 *
 * The composer picks an endpoint by name and types the model id; the URL and
 * the API key stay on the server, so a form cannot send the stored key
 * anywhere else. Registering and removing endpoints is admin-only and lives in
 * the dialog opened from here, next to where an endpoint is chosen.
 */

import { useState } from "react";
import { Plus, Server, LoaderCircle, Trash } from "lucide-react";
import { toast } from "sonner";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import {
  createLlmEndpoint,
  deleteLlmEndpoint,
  type LlmEndpoint,
  type LlmEndpointProvider,
} from "@/lib/harness";

export type ModelSource = "bedrock" | "endpoint";

export const PROVIDER_LABELS: Record<LlmEndpointProvider, string> = {
  litellm: "LiteLLM",
  openai: "OpenAI 호환",
};

/** Segmented choice between Bedrock and a registered endpoint. */
export function ModelSourceToggle({
  value,
  onChange,
}: {
  value: ModelSource;
  onChange: (next: ModelSource) => void;
}) {
  const options: Array<{ value: ModelSource; label: string }> = [
    { value: "bedrock", label: "Amazon Bedrock" },
    { value: "endpoint", label: "LLM 엔드포인트" },
  ];
  return (
    <div role="radiogroup" aria-label="모델 백엔드" className="grid grid-cols-2 gap-1.5">
      {options.map((option) => {
        const active = value === option.value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(option.value)}
            className={cn(
              "rounded-md border px-3 py-2 text-left text-sm transition-colors duration-150",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
              active ? "border-primary bg-primary-tint/50 font-medium" : "hover:bg-muted/50"
            )}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

/** Endpoint picker + model id, for the `endpoint` source. */
export function EndpointModelFields({
  endpoints,
  endpointName,
  onEndpointName,
  modelId,
  onModelId,
  isAdmin,
  onEndpointsChanged,
}: {
  endpoints: LlmEndpoint[];
  endpointName: string;
  onEndpointName: (name: string) => void;
  modelId: string;
  onModelId: (id: string) => void;
  isAdmin: boolean;
  onEndpointsChanged: (endpoints: LlmEndpoint[]) => void;
}) {
  const [manageOpen, setManageOpen] = useState(false);
  // An endpoint with no model list is admin-only (the server refuses it too).
  const usable = isAdmin ? endpoints : endpoints.filter((e) => e.models.length > 0);
  const endpoint = usable.find((e) => e.name === endpointName);
  // The harness being edited may point at an endpoint deleted since.
  const missing = !!endpointName && !endpoint;

  return (
    <div className="grid gap-3">
      <div className="grid gap-2">
        <div className="flex items-center justify-between">
          <Label htmlFor="h-endpoint">엔드포인트</Label>
          {isAdmin && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-xs"
              onClick={() => setManageOpen(true)}
            >
              <Server className="size-3.5" />
              엔드포인트 관리
            </Button>
          )}
        </div>
        {usable.length === 0 && !missing ? (
          <p className="rounded-md border border-dashed border-border px-3 py-3 text-sm text-muted-foreground">
            {isAdmin
              ? "등록된 엔드포인트가 없습니다. 엔드포인트 관리에서 LiteLLM 프록시나 LLM Gateway를 추가하세요."
              : "등록된 엔드포인트가 없습니다. 관리자에게 등록을 요청하세요."}
          </p>
        ) : (
          <Select
            value={endpointName}
            onValueChange={(name) => {
              onEndpointName(name);
              const next = usable.find((e) => e.name === name);
              // Pre-fill the first advertised model; keep a typed one otherwise.
              if (next?.models.length && !next.models.includes(modelId)) onModelId(next.models[0]);
            }}
          >
            <SelectTrigger id="h-endpoint">
              <SelectValue placeholder="엔드포인트 선택" />
            </SelectTrigger>
            <SelectContent>
              {missing && (
                <SelectItem value={endpointName} disabled>
                  {endpointName} (삭제됨)
                </SelectItem>
              )}
              {usable.map((e) => (
                <SelectItem key={e.name} value={e.name}>
                  {e.name} · {PROVIDER_LABELS[e.provider]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {endpoint && (
          <p className="truncate text-xs text-muted-foreground">{endpoint.api_base}</p>
        )}
        {missing && (
          <p className="text-xs text-destructive">
            이 엔드포인트는 더 이상 등록되어 있지 않습니다. 다른 엔드포인트를 고르세요.
          </p>
        )}
      </div>

      {endpoint && (
        <div className="grid gap-2">
          <Label htmlFor="h-endpoint-model">모델 ID</Label>
          {endpoint.models.length > 0 && !isAdmin ? (
            <Select value={modelId} onValueChange={onModelId}>
              <SelectTrigger id="h-endpoint-model">
                <SelectValue placeholder="모델 선택" />
              </SelectTrigger>
              <SelectContent>
                {endpoint.models.map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <>
              <Input
                id="h-endpoint-model"
                list="h-endpoint-models"
                value={modelId}
                onChange={(e) => onModelId(e.target.value)}
                placeholder={endpoint.provider === "litellm" ? "openai/gpt-4o" : "gpt-4o"}
                className="font-mono text-sm"
              />
              <datalist id="h-endpoint-models">
                {endpoint.models.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </>
          )}
          <p className="text-xs text-muted-foreground">
            {endpoint.provider === "litellm"
              ? "openai/모델명처럼 공급자 접두사를 붙이며, Bedrock 가드레일과 셸·파일 쓰기 도구는 쓸 수 없습니다."
              : "게이트웨이가 받는 모델 이름 그대로 적으며, Bedrock 가드레일과 셸·파일 쓰기 도구는 쓸 수 없습니다."}
          </p>
        </div>
      )}

      {isAdmin && (
        <ManageEndpointsDialog
          open={manageOpen}
          onOpenChange={setManageOpen}
          endpoints={endpoints}
          onChanged={(next, created) => {
            onEndpointsChanged(next);
            if (created) onEndpointName(created);
          }}
        />
      )}
    </div>
  );
}

const EMPTY_DRAFT = {
  name: "",
  provider: "litellm" as LlmEndpointProvider,
  apiBase: "",
  apiKey: "",
  apiFormat: "chat_completions" as "chat_completions" | "responses",
  models: "",
};

/** Admin: the registered endpoints, with add and remove. */
function ManageEndpointsDialog({
  open,
  onOpenChange,
  endpoints,
  onChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  endpoints: LlmEndpoint[];
  onChanged: (endpoints: LlmEndpoint[], created?: string) => void;
}) {
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof typeof EMPTY_DRAFT>(key: K, value: (typeof EMPTY_DRAFT)[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  const canSave =
    /^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$/.test(draft.name.trim()) &&
    /^https?:\/\/\S+$/.test(draft.apiBase.trim()) &&
    draft.apiKey.trim().length > 0;

  const add = async () => {
    setSaving(true);
    setError(null);
    try {
      const created = await createLlmEndpoint({
        name: draft.name.trim(),
        provider: draft.provider,
        api_base: draft.apiBase.trim(),
        api_key: draft.apiKey.trim(),
        api_format: draft.provider === "openai" ? draft.apiFormat : undefined,
        models: draft.models.split(/[\s,]+/).filter(Boolean),
      });
      onChanged(
        [...endpoints.filter((e) => e.name !== created.name), created].sort((a, b) =>
          a.name.localeCompare(b.name)
        ),
        created.name
      );
      toast.success(`${created.name} 엔드포인트를 등록했습니다.`);
      setDraft(EMPTY_DRAFT);
      onOpenChange(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (name: string) => {
    if (!window.confirm(`${name} 엔드포인트와 저장된 API 키를 삭제할까요?`)) return;
    setRemoving(name);
    setError(null);
    try {
      await deleteLlmEndpoint(name);
      onChanged(endpoints.filter((e) => e.name !== name));
      toast.success(`${name} 엔드포인트를 삭제했습니다.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setRemoving(null);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>LLM 엔드포인트</DialogTitle>
          <DialogDescription>
            API 키는 AgentCore Identity에 저장되고, 하네스가 모델을 부를 때만 꺼내 씁니다.
          </DialogDescription>
        </DialogHeader>

        {endpoints.length > 0 && (
          <ul className="m-0 list-none divide-y divide-border rounded-md border border-border p-0">
            {endpoints.map((e) => (
              <li key={e.name} className="flex items-center gap-3 px-3 py-2">
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium">
                    {e.name}
                    <span className="ml-2 text-xxs font-normal text-muted-foreground">
                      {PROVIDER_LABELS[e.provider]}
                      {e.api_format ? ` · ${e.api_format}` : ""}
                    </span>
                  </div>
                  <div className="truncate text-xs text-muted-foreground">{e.api_base}</div>
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="size-8 text-muted-foreground hover:text-destructive"
                  aria-label={`${e.name} 삭제`}
                  disabled={removing === e.name}
                  onClick={() => remove(e.name)}
                >
                  {removing === e.name ? <LoaderCircle className="size-4 animate-spin" /> : <Trash className="size-4" />}
                </Button>
              </li>
            ))}
          </ul>
        )}

        <div className="grid gap-3">
          <div className="caps-label-xs text-muted-foreground">새 엔드포인트</div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="ep-name">이름</Label>
              <Input
                id="ep-name"
                value={draft.name}
                onChange={(e) => set("name", e.target.value.toLowerCase())}
                placeholder="corp-gateway"
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="ep-provider">형식</Label>
              <Select value={draft.provider} onValueChange={(v) => set("provider", v as LlmEndpointProvider)}>
                <SelectTrigger id="ep-provider">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="litellm">LiteLLM</SelectItem>
                  <SelectItem value="openai">OpenAI 호환</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="ep-base">주소</Label>
            <Input
              id="ep-base"
              value={draft.apiBase}
              onChange={(e) => set("apiBase", e.target.value)}
              placeholder="https://llm-gateway.example.com/v1"
            />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="ep-key">API 키</Label>
            <Input
              id="ep-key"
              type="password"
              autoComplete="off"
              value={draft.apiKey}
              onChange={(e) => set("apiKey", e.target.value)}
            />
          </div>
          {draft.provider === "openai" && (
            <div className="grid gap-1.5">
              <Label htmlFor="ep-format">API 형식</Label>
              <Select value={draft.apiFormat} onValueChange={(v) => set("apiFormat", v as typeof draft.apiFormat)}>
                <SelectTrigger id="ep-format">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="chat_completions">Chat Completions</SelectItem>
                  <SelectItem value="responses">Responses</SelectItem>
                </SelectContent>
              </Select>
            </div>
          )}
          <div className="grid gap-1.5">
            <Label htmlFor="ep-models">모델 ID (선택)</Label>
            <Input
              id="ep-models"
              value={draft.models}
              onChange={(e) => set("models", e.target.value)}
              placeholder={draft.provider === "litellm" ? "openai/gpt-4o openai/gpt-4o-mini" : "gpt-4o gpt-4o-mini"}
              className="font-mono text-sm"
            />
            <p className="text-xs text-muted-foreground">
              관리자가 아닌 사용자는 여기 적은 모델만 쓸 수 있고, 비워 두면 관리자만 씁니다.
            </p>
          </div>
          {error && <p className="text-xs text-destructive">{error}</p>}
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            닫기
          </Button>
          <Button type="button" disabled={!canSave || saving} onClick={add}>
            {saving ? <LoaderCircle className="size-4 animate-spin" /> : <Plus className="size-4" />}
            등록
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
