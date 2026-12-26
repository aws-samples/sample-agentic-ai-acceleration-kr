"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Badge,
  StatusDot,
  humanizeStatus,
  statusVariant,
} from "@/components/ui/badge";
import {
  EmptyState,
  LoadingState,
  Notice,
  PageBody,
  PageHeader,
} from "@/app/components/PageHeader";
import { cn } from "@/lib/utils";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { BEDROCK_MODELS } from "@/lib/models";
import { useAuth } from "@/providers/AuthProvider";
import { fetchTeams } from "@/lib/settings";
import { Blocks, Bot, Check, Pencil, Terminal, Wrench, X, TriangleExclamationPoint, BookOpen, LoaderCircle, Sparkles, Trash } from "lucide-react";
import { useAppShell, useRequireRole } from "@/app/components/AppShell";
import {
  composeHarness,
  deleteHarness,
  getHarness,
  getHarnessCatalog,
  listHarnesses,
  suggestHarnessName,
  updateHarness,
  HARNESS_NAME_PATTERN,
  type ComposableRecord,
  type HarnessCatalog,
  type HarnessSummary,
  type LlmEndpoint,
  type TruncationSettings,
} from "@/lib/harness";
import { compositionFromHarness, confirmToolsField } from "./harnessComposition.mjs";
import {
  EndpointModelFields,
  ModelSourceToggle,
  PROVIDER_LABELS,
  type ModelSource,
} from "./ModelBackend";
import {
  listDeployedTargets,
  syncDeployedAgents,
  type DeployedTarget,
} from "@/lib/registry";
import {
  listKnowledgeBases,
  type KnowledgeBaseRecord,
} from "@/lib/knowledge";
import { getCapabilities } from "@/lib/capabilities";

/**
 * A knowledge base that can actually be attached.
 *
 * `gateway_arn` is null until provisioning reaches its last step, and it is the
 * only thing the composer sends — narrowing the type here keeps every use below
 * from needing a non-null assertion.
 */
type AttachableKnowledgeBase = KnowledgeBaseRecord & { gateway_arn: string };

const BUILTIN_LABELS: Record<string, { label: string; description: string }> = {
  agentcore_browser: {
    label: "브라우저",
    description: "관리형 웹 브라우징과 자동화",
  },
  agentcore_code_interpreter: {
    label: "Code Interpreter",
    description: "샌드박스에서 Python·JS 실행",
  },
};

/**
 * A selectable row; disabled rows explain why they can't be composed.
 *
 * Rows in a group share one bordered container (see `SelectRowGroup`) rather than
 * each drawing its own outline — a list of eight separately-bordered rows read
 * as eight cards instead of one list.
 */
function SelectRow({
  selected,
  disabled,
  title,
  subtitle,
  onToggle,
}: {
  selected: boolean;
  disabled?: boolean;
  title: string;
  subtitle?: string | null;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onToggle}
      aria-pressed={selected}
      className={cn(
        "flex w-full items-start gap-2.5 px-3 py-2 text-left",
        "transition-colors duration-150 ease-snap",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/40",
        disabled
          ? "cursor-not-allowed opacity-50"
          : selected
            ? "bg-accent"
            : "hover:bg-muted"
      )}
    >
      <span
        className={cn(
          "mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-sm border transition-colors",
          selected
            ? "border-primary bg-primary text-primary-foreground"
            : "border-input bg-background"
        )}
      >
        {selected && <Check className="size-3" strokeWidth={3} />}
      </span>
      <span className="min-w-0 flex-1">
        <span
          className={cn(
            "block truncate text-sm",
            selected ? "font-semibold text-foreground" : "font-medium text-foreground/85"
          )}
        >
          {title}
        </span>
        {subtitle && (
          <span className="mt-0.5 block text-xs leading-normal text-muted-foreground">
            {subtitle}
          </span>
        )}
      </span>
    </button>
  );
}

/** Shared container for a run of SelectRows. */
function SelectRowGroup({
  children,
  className,
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "divide-y divide-border overflow-hidden rounded-md border border-border",
        className
      )}
    >
      {children}
    </div>
  );
}

/** Lists longer than this get a filter input; the registry keeps growing but
 *  the section shouldn't. */
const FILTER_THRESHOLD = 8;

type SelectListItem = {
  key: string;
  title: string;
  subtitle?: string | null;
  disabled?: boolean;
};

/**
 * A SelectRowGroup that stays usable as the registry grows: the list scrolls
 * past ~5 rows instead of stretching the page, and long lists get a text
 * filter. Selection lives in the parent so filtering never drops state.
 */
function SelectList({
  items,
  selectedKeys,
  onToggle,
}: {
  items: SelectListItem[];
  selectedKeys: string[];
  onToggle: (key: string) => void;
}) {
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const visible = q
    ? items.filter((item) =>
        `${item.title} ${item.subtitle ?? ""}`.toLowerCase().includes(q)
      )
    : items;

  return (
    <div className="space-y-1.5">
      {items.length > FILTER_THRESHOLD && (
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="이름이나 설명으로 검색"
          className="h-8 text-xs"
        />
      )}
      {visible.length === 0 ? (
        <p className="px-1 text-xs text-muted-foreground">
          검색과 일치하는 항목이 없습니다.
        </p>
      ) : (
        <SelectRowGroup className="max-h-60 overflow-y-auto">
          {visible.map((item) => (
            <SelectRow
              key={item.key}
              selected={selectedKeys.includes(item.key)}
              disabled={item.disabled}
              title={item.title}
              subtitle={item.subtitle}
              onToggle={() => onToggle(item.key)}
            />
          ))}
        </SelectRowGroup>
      )}
    </div>
  );
}

function Section({
  icon: Icon,
  title,
  hint,
  selectedCount,
  children,
}: {
  icon: typeof Bot;
  title: string;
  hint?: string;
  selectedCount?: number;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5">
        <Icon className="size-3.5 text-muted-foreground" />
        <Label className="text-sm font-semibold text-foreground">{title}</Label>
        {selectedCount != null && selectedCount > 0 && (
          <Badge shape="count" variant="secondary">
            {selectedCount}
          </Badge>
        )}
      </div>
      {hint && (
        <p className="text-xs leading-normal text-muted-foreground">{hint}</p>
      )}
      {children}
    </div>
  );
}

/** Group the shared Bedrock catalog by provider, plus any id the API returned
 *  that isn't in the catalog so an existing default is never silently dropped. */
function modelGroups(extraId?: string): Array<{
  provider: string;
  models: Array<{ id: string; label: string }>;
}> {
  const groups = new Map<string, Array<{ id: string; label: string }>>();
  for (const model of BEDROCK_MODELS) {
    // A superseded model is offered only to the harness that already runs it.
    if (model.legacy && model.id !== extraId) continue;
    const list = groups.get(model.provider) ?? [];
    list.push({ id: model.id, label: model.label });
    groups.set(model.provider, list);
  }
  if (extraId && !BEDROCK_MODELS.some((m) => m.id === extraId)) {
    groups.set("기타", [{ id: extraId, label: extraId }]);
  }
  return Array.from(groups, ([provider, models]) => ({ provider, models }));
}

function toggle(list: string[], value: string): string[] {
  return list.includes(value)
    ? list.filter((v) => v !== value)
    : [...list, value];
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Poll until the harness leaves CREATING / UPDATING.
 *
 * POST and PUT /api/harnesses answer as soon as AWS accepts the call — holding
 * the response for the full provisioning (~2min, both ways) ran into the
 * Next.js proxy's 30s timeout, which answers 500 itself. Each poll is a
 * sub-second request.
 */
async function waitForHarness(harnessId: string): Promise<HarnessSummary> {
  for (let i = 0; i < 60; i++) {
    const summary = await getHarness(harnessId);
    if (summary.status !== "CREATING" && summary.status !== "UPDATING") {
      return summary;
    }
    await sleep(3000);
  }
  throw new Error("하네스 작업이 3분 안에 끝나지 않았습니다. 목록에서 상태를 확인하세요.");
}

const TRUNCATION_STRATEGIES: Array<{
  value: TruncationSettings["strategy"];
  label: string;
  hint: string;
}> = [
  {
    value: "summarization",
    label: "요약",
    hint: "오래된 턴을 요약으로 압축 (기본값)",
  },
  {
    value: "sliding_window",
    label: "슬라이딩 윈도우",
    hint: "최근 N개 메시지만 유지 (비우면 150)",
  },
  { value: "none", label: "없음", hint: "잘라내지 않음" },
];

/** "" or a non-number leaves the field unset; the server applies its default. */
function optionalInt(value: string): number | undefined {
  const n = parseInt(value, 10);
  return Number.isFinite(n) && n > 0 ? n : undefined;
}

function splitList(value: string): string[] {
  return value
    .split(/[,\n]/)
    .map((v) => v.trim())
    .filter(Boolean);
}

/** Poll until the server's background registration puts the harness in the registry. */
async function waitForRegistration(
  harnessArn: string
): Promise<DeployedTarget | null> {
  for (let i = 0; i < 20; i++) {
    const { targets } = await listDeployedTargets();
    const target = targets.find((t) => t.arn === harnessArn) ?? null;
    if (target?.registered) return target;
    await sleep(3000);
  }
  return null;
}

const WIZARD_STEPS = [
  { label: "기본 정보", hint: "이름·모델·프롬프트" },
  { label: "도구·스킬", hint: "MCP·스킬·지식 베이스" },
  { label: "고급 설정", hint: "한도·팀·메모리" },
  { label: "검토", hint: "확인 후 만들기" },
] as const;

/**
 * The composer is one long form broken into steps, so a first-time author sees
 * one decision at a time. Steps already reached (or every step, when editing)
 * stay clickable, so the wizard never traps someone who wants to jump back.
 */
function WizardSteps({
  current,
  reached,
  onSelect,
}: {
  current: number;
  reached: number;
  onSelect: (step: number) => void;
}) {
  return (
    <ol className="grid grid-cols-4 gap-2">
      {WIZARD_STEPS.map((step, i) => {
        const done = i < current;
        const active = i === current;
        const open = i <= reached;
        return (
          <li key={step.label}>
            <button
              type="button"
              disabled={!open}
              onClick={() => onSelect(i)}
              aria-current={active ? "step" : undefined}
              className={cn(
                "flex w-full items-center gap-3 border-t-2 pt-3 text-left transition-colors",
                active ? "border-primary" : done ? "border-foreground/30" : "border-border",
                open ? "cursor-pointer" : "cursor-not-allowed"
              )}
            >
              <span
                className={cn(
                  "flex size-6 shrink-0 items-center justify-center rounded-full text-xs font-semibold tabular-nums",
                  active
                    ? "bg-primary text-primary-foreground"
                    : done
                      ? "bg-foreground/80 text-background"
                      : "border border-border-strong text-muted-foreground"
                )}
              >
                {done ? <Check className="size-3.5" /> : i + 1}
              </span>
              <span className="min-w-0">
                <span
                  className={cn(
                    "block truncate text-sm",
                    active ? "font-semibold text-foreground" : "font-medium text-foreground/75"
                  )}
                >
                  {step.label}
                </span>
                <span className="block truncate text-xxs text-muted-foreground">{step.hint}</span>
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

/** One line of the review step: a label and what was chosen for it. */
function ReviewRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_minmax(0,1fr)] gap-4 py-3 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-foreground">{children}</dd>
    </div>
  );
}

function reviewList(names: string[]): React.ReactNode {
  if (names.length === 0) return <span className="text-muted-foreground">없음</span>;
  return (
    <span className="flex flex-wrap gap-1.5">
      {names.map((n) => (
        <Badge key={n} shape="tag" variant="secondary">{n}</Badge>
      ))}
    </span>
  );
}

export default function HarnessPage() {
  const router = useRouter();
  const { config, saveConfig } = useAppShell();
  // Composing is open to everyone; deleting a harness and bulk registry sync are
  // not (see `server/routes/harness.py`). Only those two controls are gated, so
  // the page itself renders for any signed-in user.
  const { allowed: isAdmin } = useRequireRole(["admin"]);
  const { user } = useAuth();
  const myTeams = user?.teams ?? [];
  const [teamOptions, setTeamOptions] = useState<string[]>(myTeams);
  const [team, setTeam] = useState<string>(myTeams.length === 1 ? myTeams[0] : "");
  useEffect(() => {
    if (!isAdmin) return;
    fetchTeams()
      .then((r) => setTeamOptions(r.teams.map((t) => t.name)))
      .catch(() => setTeamOptions(myTeams));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAdmin]);

  const [catalog, setCatalog] = useState<HarnessCatalog | null>(null);
  const [harnesses, setHarnesses] = useState<HarnessSummary[]>([]);
  // Registry status per harness ARN, so a harness that failed to register is
  // visible here rather than only in the transient warning banner.
  const [registryByArn, setRegistryByArn] = useState<Record<string, DeployedTarget>>({});
  const [registering, setRegistering] = useState<string | null>(null);
  const [registryEnabled, setRegistryEnabled] = useState(true);
  // Only the catalogue's first load is waited on, and only by what needs it
  // (tool step, review, submit). Reloads after a save keep the form on screen.
  const [catalogLoading, setCatalogLoading] = useState(true);
  // The `?edit=` deep link needs the list as well as the catalogue.
  const [harnessesLoaded, setHarnessesLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // Which phase of the create flow is running, for the submit button label.
  const [savingPhase, setSavingPhase] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [modelId, setModelId] = useState("");
  // Bedrock, or a registered LLM endpoint. The endpoint's model id is kept
  // apart from the Bedrock pick so switching back and forth loses neither.
  const [modelSource, setModelSource] = useState<ModelSource>("bedrock");
  const [endpointName, setEndpointName] = useState("");
  const [endpointModelId, setEndpointModelId] = useState("");
  const [llmEndpoints, setLlmEndpoints] = useState<LlmEndpoint[]>([]);
  const [mcpIds, setMcpIds] = useState<string[]>([]);
  const [skillIds, setSkillIds] = useState<string[]>([]);
  // Bucket skills, selected by S3 uri: the registry-off skill picker (registry-on
  // uses skillIds / the registry records instead).
  const [skillBucketUris, setSkillBucketUris] = useState<string[]>([]);
  const [builtins, setBuiltins] = useState<string[]>([]);
  const [knowledgeBases, setKnowledgeBases] = useState<AttachableKnowledgeBase[]>([]);
  const [gatewayArns, setGatewayArns] = useState<string[]>([]);
  // AWS toolkit skill globs are not offered in the UI any more, but a harness
  // composed when they were still has them; carried through an edit unchanged.
  const [awsSkillPaths, setAwsSkillPaths] = useState<string[]>([]);

  // Advanced options. Strings, so an emptied field means "server default".
  const [maxTokens, setMaxTokens] = useState("");
  const [maxIterations, setMaxIterations] = useState("");
  const [timeoutSeconds, setTimeoutSeconds] = useState("");
  const [allowedTools, setAllowedTools] = useState("");
  // Tools that ask the person in the chat before they run (comma-separated,
  // same pattern syntax as the allow-list).
  const [confirmTools, setConfirmTools] = useState("");
  // False when the server could not read what is marked on the harness being edited.
  const [confirmKnown, setConfirmKnown] = useState(true);
  const [truncationStrategy, setTruncationStrategy] =
    useState<TruncationSettings["strategy"]>("summarization");
  const [truncationCount, setTruncationCount] = useState("");
  const [memoryExpiryDays, setMemoryExpiryDays] = useState("");

  // The harness being edited, or null when composing a new one. Editing reuses
  // the compose form: same fields, but the name is fixed (the API cannot
  // rename) and the description is left to the registry record.
  const [editing, setEditing] = useState<HarnessSummary | null>(null);
  const [loadingEdit, setLoadingEdit] = useState<string | null>(null);
  // Sources on the harness that no catalogue row explains any more. Saving
  // replaces the tool list, so these would be lost — say so before it happens.
  const [unmatched, setUnmatched] = useState<string[]>([]);
  // Wizard position, and the furthest step opened so far (clickable in the bar).
  const [step, setStep] = useState(0);
  const [reached, setReached] = useState(0);
  const goTo = (next: number) => {
    setStep(next);
    setReached((r) => Math.max(r, next));
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const load = useCallback(async () => {
    setError(null);
    const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
    // Each response is applied as it lands rather than behind one Promise.all:
    // the catalogue alone took ~1.3 s and held back the whole page with it.
    await Promise.all([
      getCapabilities()
        .then((caps) => setRegistryEnabled(caps.registryEnabled))
        .catch(fail),
      getHarnessCatalog()
        .then((cat) => {
          setCatalog(cat);
          setModelId((prev) => prev || cat.default_model_id);
          setLlmEndpoints(cat.llm_endpoints ?? []);
        })
        .catch(fail)
        .finally(() => setCatalogLoading(false)),
      listHarnesses()
        .catch(() => [] as HarnessSummary[])
        .then((list) => {
          setHarnesses(list);
          setHarnessesLoaded(true);
        }),
      // Registry annotation is supplementary; the page works without it.
      listDeployedTargets()
        .catch(() => ({ targets: [] as DeployedTarget[], unregistered: 0 }))
        .then((deployed) =>
          setRegistryByArn(
            Object.fromEntries(
              deployed.targets
                .filter((t) => t.kind === "harness")
                .map((t) => [t.arn, t])
            )
          )
        ),
      // Knowledge bases are optional too: the feature may not be provisioned,
      // in which case the section below simply has nothing to offer.
      listKnowledgeBases("READY")
        .catch(() => [] as KnowledgeBaseRecord[])
        .then((knowledge) =>
          setKnowledgeBases(
            knowledge.filter((kb): kb is AttachableKnowledgeBase => !!kb.gateway_arn)
          )
        ),
    ]);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const resetForm = useCallback(() => {
    setEditing(null);
    setStep(0);
    setReached(0);
    setUnmatched([]);
    setName("");
    setDescription("");
    setSystemPrompt("");
    setModelId(catalog?.default_model_id ?? "");
    setModelSource("bedrock");
    setEndpointName("");
    setEndpointModelId("");
    setMcpIds([]);
    setSkillIds([]);
    setSkillBucketUris([]);
    setBuiltins([]);
    setGatewayArns([]);
    setAwsSkillPaths([]);
    setMaxTokens("");
    setMaxIterations("");
    setTimeoutSeconds("");
    setAllowedTools("");
    setConfirmTools("");
    setConfirmKnown(true);
    setTruncationStrategy("summarization");
    setTruncationCount("");
    setMemoryExpiryDays("");
  }, [catalog?.default_model_id]);

  // An edit opened from the registry's 구성 수정 goes back there when it ends,
  // saved or not; one opened from the header's 확인 필요 stays on this page.
  const closeEdit = () => {
    resetForm();
    if (editLink.current) router.push("/registry");
  };

  /** Load a harness into the form. The listing row lacks the detail fields, so
   *  this fetches the full record first. */
  const startEdit = async (harness: HarnessSummary) => {
    if (!catalog) return;
    setLoadingEdit(harness.harness_id);
    setError(null);
    setNotice(null);
    try {
      const detail = await getHarness(harness.harness_id);
      const composition = compositionFromHarness(detail, catalog, knowledgeBases);
      setEditing(detail);
      // Editing starts at the top, but every step is already filled in.
      setStep(0);
      setReached(WIZARD_STEPS.length - 1);
      setName(detail.harness_name);
      setDescription("");
      setSystemPrompt(detail.system_prompt ?? "");
      const onEndpoint = !!detail.model_provider && detail.model_provider !== "bedrock";
      setModelSource(onEndpoint ? "endpoint" : "bedrock");
      setEndpointName(onEndpoint ? detail.model_endpoint ?? "" : "");
      setEndpointModelId(onEndpoint ? detail.model_id ?? "" : "");
      setModelId(onEndpoint ? catalog.default_model_id : detail.model_id ?? catalog.default_model_id);
      setMcpIds(composition.mcpIds);
      setSkillIds(composition.skillIds);
      setSkillBucketUris(composition.skillBucketUris);
      setBuiltins(composition.builtins);
      setGatewayArns(composition.gatewayArns);
      setAwsSkillPaths(composition.awsSkillPaths);
      setMaxTokens(detail.max_tokens ? String(detail.max_tokens) : "");
      setMaxIterations(detail.max_iterations ? String(detail.max_iterations) : "");
      setTimeoutSeconds(detail.timeout_seconds ? String(detail.timeout_seconds) : "");
      setAllowedTools((detail.allowed_tools ?? []).join(", "));
      setConfirmTools((detail.confirm_tools ?? []).join(", "));
      setConfirmKnown(detail.confirm_tools !== null);
      setTruncationStrategy(detail.truncation?.strategy ?? "sliding_window");
      setTruncationCount(
        detail.truncation?.messages_count ? String(detail.truncation.messages_count) : ""
      );
      setMemoryExpiryDays(
        detail.memory?.event_expiry_days ? String(detail.memory.event_expiry_days) : ""
      );
      setUnmatched([
        ...composition.unmatched.mcpUrls.map((url) => `MCP ${url}`),
        ...composition.unmatched.skillUris.map((uri) => `Skill ${uri}`),
      ]);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingEdit(null);
    }
  };

  const nameValid = editing ? true : HARNESS_NAME_PATTERN.test(name.trim());
  const onEndpoint = modelSource === "endpoint";
  const selectedEndpoint = llmEndpoints.find((e) => e.name === endpointName);
  // What the request names: the endpoint's model with the endpoint, or Bedrock's.
  const effectiveModelId = (onEndpoint ? endpointModelId : modelId).trim();
  const modelValid = !onEndpoint || (!!selectedEndpoint && !!effectiveModelId);
  const stepOneValid = nameValid && modelValid;

  const truncation: TruncationSettings = {
    strategy: truncationStrategy,
    messages_count:
      truncationStrategy === "sliding_window" ? optionalInt(truncationCount) : undefined,
  };

  const save = async () => {
    if (!editing) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      // Every selection field goes, empty or not: UpdateHarness replaces the
      // tool and skill lists, so what is ticked is what the harness will have.
      // Model and cap always go together — the API requires modelId whenever
      // the model block is sent, and the cap lives inside that block.
      await updateHarness(editing.harness_id, {
        system_prompt: systemPrompt.trim(),
        model_id: effectiveModelId || undefined,
        model_endpoint: onEndpoint ? endpointName : undefined,
        max_tokens: optionalInt(maxTokens),
        mcp_record_ids: mcpIds,
        skill_record_ids: skillIds,
        skill_bucket_uris: skillBucketUris,
        aws_skill_paths: awsSkillPaths,
        builtin_tools: builtins,
        gateway_arns: gatewayArns,
        allowed_tools: splitList(allowedTools),
        confirm_tools: confirmToolsField(confirmTools, "update", Boolean(catalog?.tool_confirmation), confirmKnown),
        max_iterations: optionalInt(maxIterations),
        timeout_seconds: optionalInt(timeoutSeconds),
        truncation,
      });

      setSavingPhase("새 버전을 배포하는 중…");
      const harness = await waitForHarness(editing.harness_id);
      if (harness.status !== "READY") {
        setError(
          harness.failure_reason ||
            `하네스 수정이 실패했습니다 (status: ${harness.status ?? "unknown"}).`
        );
      } else {
        toast.success(
          `${harness.harness_name} 을 수정했습니다 (버전 ${harness.version ?? "?"}). ` +
            "이 에이전트에 묶인 대화는 다음 턴부터 새 정의를 씁니다."
        );
        await load();
        closeEdit();
        return;
      }
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
      setSavingPhase(null);
    }
  };

  const submit = async () => {
    if (editing) return save();
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      // Answers as soon as CreateHarness is accepted; provisioning and registry
      // registration continue on the server. The phases below are polls.
      const result = await composeHarness({
        name: name.trim(),
        team: team || undefined,
        description: description.trim() || undefined,
        system_prompt: systemPrompt.trim() || undefined,
        model_id: effectiveModelId || undefined,
        model_endpoint: onEndpoint ? endpointName : undefined,
        mcp_record_ids: mcpIds,
        skill_record_ids: skillIds,
        skill_bucket_uris: skillBucketUris,
        builtin_tools: builtins,
        gateway_arns: gatewayArns,
        allowed_tools: splitList(allowedTools).length ? splitList(allowedTools) : undefined,
        confirm_tools: confirmToolsField(confirmTools, "create", Boolean(catalog?.tool_confirmation)),
        max_tokens: optionalInt(maxTokens),
        max_iterations: optionalInt(maxIterations),
        timeout_seconds: optionalInt(timeoutSeconds),
        truncation,
        memory_event_expiry_days: optionalInt(memoryExpiryDays),
      });

      setSavingPhase("에이전트를 준비하는 중…");
      const harness = await waitForHarness(result.harness.harness_id);
      if (harness.status !== "READY") {
        setError(
          harness.failure_reason ||
            `하네스 생성이 실패했습니다 (status: ${harness.status ?? "unknown"}).`
        );
        await load();
        return;
      }

      setSavingPhase("레지스트리에 등록하는 중…");
      const target = await waitForRegistration(harness.harness_arn);
      if (!target?.record_id) {
        setNotice(
          "하네스는 생성됐지만 레지스트리 등록이 아직 끝나지 않았습니다. " +
            "잠시 후 목록에서 등록 상태를 확인하세요."
        );
        await load();
        return;
      }

      // Bind chat to the new agent straight away — that's the point of composing.
      saveConfig({
        ...(config ?? {}),
        selectedAgent: {
          recordId: target.record_id,
          name: target.record_name ?? harness.harness_name,
          description: description.trim() || undefined,
          harnessArn: harness.harness_arn,
          agentRuntimeArn: harness.runtime_arn ?? undefined,
        },
      });
      router.push("/");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
      setSavingPhase(null);
    }
  };

  const removeHarness = async (harnessId: string) => {
    setError(null);
    setNotice(null);
    try {
      const { deprecated_records: deprecated } = await deleteHarness(harnessId);
      if (deprecated.length > 0) {
        setNotice(
          `하네스를 삭제하고 연결된 레지스트리 레코드 ${deprecated.length}건을 사용 중단 처리했습니다.`
        );
      }
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  /** Register a harness whose automatic registration failed or was never run. */
  const registerHarness = async (harness: HarnessSummary) => {
    setRegistering(harness.harness_arn);
    setError(null);
    setNotice(null);
    try {
      const result = await syncDeployedAgents([harness.harness_arn]);
      if (result.failed.length > 0) {
        setError(result.failed.map((f) => `${f.name}: ${f.error}`).join("\n"));
      } else if (result.registered.length > 0) {
        setNotice(`${harness.harness_name}을 레지스트리에 등록했습니다.`);
      }
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setRegistering(null);
    }
  };

  const composableCount = (records: ComposableRecord[]) =>
    records.filter((r) => r.composable).length;

  // The registry lists every working harness agent; these are the ones it
  // cannot show — still provisioning, failed, or never registered — offered
  // from the page header. An absent
  // registry entry means the registry couldn't be read, not that it's missing.
  const needsLook = harnesses.filter((h) => {
    const target = registryByArn[h.harness_arn];
    return h.status !== "READY" || (target ? !target.registered : false);
  });

  // `/harness?edit=<id>` — the registry's 구성 수정 — opens that harness in
  // the wizard once the catalogue and list are in.
  const editLink = useRef<string | null>(null);
  useEffect(() => {
    if (!harnessesLoaded || !catalog || editLink.current !== null) return;
    const id = new URLSearchParams(window.location.search).get("edit") ?? "";
    editLink.current = id;
    const target = id ? harnesses.find((h) => h.harness_id === id) : undefined;
    if (target) void startEdit(target);
    // startEdit is recreated each render; the ref makes this run once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [harnessesLoaded, catalog, harnesses]);

  return (
    <>
      <PageHeader
        icon={Blocks}
        title="에이전트 하네스"
        hint="레지스트리 구성요소를 조합해 에이전트를 만듭니다"
        actions={
          // Page-level status, so it sits in the header rather than inside
          // the wizard: the harnesses the registry cannot show.
          !editing && needsLook.length > 0 ? (
            <Popover>
              <PopoverTrigger asChild>
                <Button variant="outline" size="sm">
                  <StatusDot variant="warning" className="size-2" />
                  확인 필요
                  <span className="tabular-nums text-muted-foreground">{needsLook.length}</span>
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" className="w-[26rem] p-0">
                <div className="border-b border-border px-4 py-3">
                  <p className="text-sm font-semibold">확인이 필요한 하네스</p>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    만드는 중이거나, 실패했거나, 등록되지 않아 레지스트리에 보이지 않는 하네스입니다.
                  </p>
                </div>
                <ul className="m-0 max-h-96 list-none divide-y divide-border overflow-auto p-0">
                  {needsLook.map((harness) => {
                    const target = registryByArn[harness.harness_arn];
                    const missing = target ? !target.registered : false;
                    const variant = statusVariant(harness.status);
                    return (
                      <li key={harness.harness_id} className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          <span className="min-w-0 flex-1 truncate text-sm font-semibold">
                            {harness.harness_name}
                          </span>
                          {harness.status && harness.status !== "READY" ? (
                            <Badge shape="chip" variant={variant} title={harness.status}>
                              <StatusDot variant={variant} />
                              {humanizeStatus(harness.status)}
                            </Badge>
                          ) : (
                            missing && (
                              <Badge shape="tag" variant={target?.retired ? "secondary" : "warning"}>
                                {target?.retired ? "레지스트리 사용 중단" : "레지스트리 미등록"}
                              </Badge>
                            )
                          )}
                        </div>
                        {harness.failure_reason && (
                          <p className="mt-1 text-xs leading-normal text-destructive">
                            {harness.failure_reason}
                          </p>
                        )}
                        {isAdmin && (
                          <div className="mt-2 flex items-center justify-end gap-1">
                            {/* Manual registration goes through the
                                account-wide registry sync, which is admin-only;
                                it covers a background registration that failed. */}
                            {missing && !target?.reason && (
                              <Button
                                size="sm"
                                variant="outline"
                                disabled={registering === harness.harness_arn}
                                onClick={() => registerHarness(harness)}
                              >
                                {registering === harness.harness_arn && (
                                  <LoaderCircle className="size-3.5 animate-spin" />
                                )}
                                {target?.retired ? "새 레코드로 재등록" : "레지스트리에 등록"}
                              </Button>
                            )}
                            {harness.status === "READY" && (
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={saving || loadingEdit !== null || !catalog}
                                onClick={() => startEdit(harness)}
                              >
                                {loadingEdit === harness.harness_id ? (
                                  <LoaderCircle className="size-3.5 animate-spin" />
                                ) : (
                                  <Pencil className="size-3.5" />
                                )}
                                수정
                              </Button>
                            )}
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-destructive hover:bg-destructive/10 hover:text-destructive"
                              onClick={() => removeHarness(harness.harness_id)}
                            >
                              <Trash className="size-3.5" />
                              삭제
                            </Button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </PopoverContent>
            </Popover>
          ) : undefined
        }
      />

      <PageBody>
        {error && (
          <Notice tone="error" icon={TriangleExclamationPoint}>
            {error}
          </Notice>
        )}

        {notice && (
          <Notice tone="warning" icon={TriangleExclamationPoint}>
            {notice}
          </Notice>
        )}

        {catalog && !catalog.configured ? (
          <EmptyState
            icon={TriangleExclamationPoint}
            title="하네스 실행 역할이 설정되지 않았습니다"
            description={
              <>
                <code>infra/modules/iam</code>을 배포하고{" "}
                <code>HARNESS_EXECUTION_ROLE_ARN</code>을 서버에 설정하세요.
              </>
            }
          />
        ) : (
          (
            <div className="mx-auto w-full max-w-4xl space-y-5">
              {editing && (
                <Notice tone="info" icon={Pencil}>
                  <strong>{editing.harness_name}</strong> 을 수정하고 있습니다
                  {editing.version ? ` (현재 버전 ${editing.version})` : ""}. 저장하면 새 버전이
                  만들어지고 DEFAULT 엔드포인트가 그쪽으로 옮겨집니다.
                </Notice>
              )}

              {editing && unmatched.length > 0 && (
                <Notice tone="error" icon={TriangleExclamationPoint}>
                  다음 구성요소는 카탈로그에서 찾을 수 없어 저장 시 제거됩니다:
                  <ul className="mt-1 list-disc pl-4 font-mono text-xxs">
                    {unmatched.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </Notice>
              )}

              <WizardSteps current={step} reached={reached} onSelect={goTo} />

              {step === 0 && (
              <Card>
                <CardHeader>
                  <CardTitle>기본 정보</CardTitle>
                  <CardDescription>
                    {editing
                      ? "이름은 바꿀 수 없고, 설명은 레지스트리 레코드에서 관리합니다."
                      : "조합한 에이전트는 레지스트리의 에이전트 탭에 등록됩니다."}
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="grid gap-2">
                    <Label htmlFor="h-name">이름</Label>
                    <Input
                      id="h-name"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="research_agent"
                      disabled={!!editing}
                    />
                    {!editing && name.trim() && !nameValid && (
                      <p className="text-xs text-destructive">
                        영문자로 시작하고 영문, 숫자, <code>_</code> 만 40자까지
                        사용할 수 있습니다 (하이픈·점 불가).
                        {suggestHarnessName(name) && (
                          <>
                            {" "}
                            <button
                              type="button"
                              className="underline"
                              onClick={() => setName(suggestHarnessName(name))}
                            >
                              {suggestHarnessName(name)} 로 변경
                            </button>
                          </>
                        )}
                      </p>
                    )}
                  </div>

                  {!editing && (
                    <div className="grid gap-2">
                      <Label htmlFor="h-desc">설명</Label>
                      <Input
                        id="h-desc"
                        value={description}
                        onChange={(e) => setDescription(e.target.value)}
                      />
                    </div>
                  )}

                  <div className="grid gap-2">
                    <Label>모델 백엔드</Label>
                    <ModelSourceToggle value={modelSource} onChange={setModelSource} />
                  </div>

                  {onEndpoint && catalogLoading ? (
                    <LoadingState label="엔드포인트를 불러오는 중…" />
                  ) : onEndpoint ? (
                    <EndpointModelFields
                      endpoints={llmEndpoints}
                      endpointName={endpointName}
                      onEndpointName={setEndpointName}
                      modelId={endpointModelId}
                      onModelId={setEndpointModelId}
                      isAdmin={isAdmin}
                      onEndpointsChanged={setLlmEndpoints}
                    />
                  ) : (
                  <div className="grid gap-2">
                    <Label htmlFor="h-model">모델</Label>
                    <Select value={modelId} onValueChange={setModelId}>
                      <SelectTrigger id="h-model">
                        <SelectValue placeholder="모델 선택" />
                      </SelectTrigger>
                      <SelectContent>
                        {modelGroups(catalog?.default_model_id).map((group) => (
                          <SelectGroup key={group.provider}>
                            <SelectLabel>{group.provider}</SelectLabel>
                            {group.models.map((model) => (
                              <SelectItem key={model.id} value={model.id}>
                                {model.label}
                              </SelectItem>
                            ))}
                          </SelectGroup>
                        ))}
                      </SelectContent>
                    </Select>
                    <p className="truncate text-xs text-muted-foreground">
                      {modelId}
                    </p>
                  </div>
                  )}

                  <div className="grid gap-2">
                    <Label htmlFor="h-prompt">시스템 프롬프트</Label>
                    <Textarea
                      id="h-prompt"
                      rows={4}
                      value={systemPrompt}
                      onChange={(e) => setSystemPrompt(e.target.value)}
                      placeholder="당신은 도움이 되는 어시스턴트입니다."
                    />
                  </div>
                </CardContent>
              </Card>
              )}

              {(step === 1 || step === 3) && !catalog && catalogLoading && (
                <Card>
                  <CardContent className="py-10">
                    <LoadingState label="카탈로그를 불러오는 중…" />
                  </CardContent>
                </Card>
              )}

              {step === 1 && catalog && (
              <Card>
                <CardHeader>
                  <CardTitle>도구·스킬</CardTitle>
                  <CardDescription>
                    레지스트리에 등록된 MCP 서버와 스킬을 조합합니다. shell과
                    file_operations는 기본 제공됩니다.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-4">
                  {registryEnabled && (
                    <Section
                      icon={Wrench}
                      title={`MCP 서버 (선택 가능 ${composableCount(catalog.mcp_servers)})`}
                      hint="엔드포인트가 등록된 MCP 서버를 선택할 수 있습니다. 채팅의 앱 뷰어는 도구를 제공한 서버를 하나로 확인할 때 열립니다. 기본 Code Interpreter를 함께 쓸 수 있으며, 서버 이름이 겹치거나 브라우저·게이트웨이를 섞은 경우 일부 호출은 텍스트 결과만 표시합니다."
                      selectedCount={mcpIds.length}
                    >
                      {catalog.mcp_servers.length === 0 ? (
                        <p className="text-xs text-muted-foreground">
                          등록된 MCP 레코드가 없습니다.
                        </p>
                      ) : (
                        <SelectList
                          items={catalog.mcp_servers.map((record) => ({
                            key: record.record_id,
                            title: record.name,
                            subtitle: record.reason || record.description,
                            disabled: !record.composable,
                          }))}
                          selectedKeys={mcpIds}
                          onToggle={(key) => setMcpIds((prev) => toggle(prev, key))}
                        />
                      )}
                    </Section>
                  )}

                  {registryEnabled && (
                    <Section
                      icon={Sparkles}
                      title={`레지스트리 스킬 (선택 가능 ${composableCount(catalog.skills)})`}
                      hint="선택한 SKILL.md는 하네스가 읽을 수 있도록 S3에 게시됩니다."
                      selectedCount={skillIds.length}
                    >
                      {catalog.skills.length === 0 ? (
                        <p className="text-xs text-muted-foreground">
                          등록된 스킬 레코드가 없습니다.
                        </p>
                      ) : (
                        <SelectList
                          items={catalog.skills.map((record) => ({
                            key: record.record_id,
                            title: record.name,
                            subtitle: record.reason || record.description,
                            disabled: !record.composable,
                          }))}
                          selectedKeys={skillIds}
                          onToggle={(key) => setSkillIds((prev) => toggle(prev, key))}
                        />
                      )}
                    </Section>
                  )}

                  {/* The registry-off skill source. With the registry on it is
                      normally hidden (records are the source) — except while
                      editing a harness that already carries bucket skills, which
                      would otherwise be preserved invisibly with no way to
                      remove them. */}
                  {(!registryEnabled || skillBucketUris.length > 0) && (
                    <Section
                      icon={Sparkles}
                      title={`스킬 버킷 (${catalog.bucket_skills.length}개)`}
                      hint={
                        registryEnabled
                          ? "이 하네스에 직접 붙은 업로드 번들입니다."
                          : "스킬 버킷의 업로드 번들을 하네스에 붙입니다."
                      }
                      selectedCount={skillBucketUris.length}
                    >
                      {catalog.bucket_skills.length === 0 ? (
                        <p className="text-xs text-muted-foreground">
                          버킷에 업로드된 스킬이 없습니다.
                        </p>
                      ) : (
                        <SelectList
                          items={catalog.bucket_skills.map((skill) => ({
                            key: skill.uri,
                            title: skill.name,
                            subtitle: skill.description,
                          }))}
                          selectedKeys={skillBucketUris}
                          onToggle={(key) =>
                            setSkillBucketUris((prev) => toggle(prev, key))
                          }
                        />
                      )}
                    </Section>
                  )}

                  <Section
                    icon={BookOpen}
                    title={`지식 베이스 (선택 가능 ${knowledgeBases.length})`}
                    hint="선택한 지식 베이스는 Retrieve MCP 도구로 붙습니다. 준비된 것만 나옵니다."
                    selectedCount={gatewayArns.length}
                  >
                    {knowledgeBases.length === 0 ? (
                      <p className="text-xs text-muted-foreground">
                        사용할 수 있는 지식 베이스가 없습니다.{" "}
                        <button
                          type="button"
                          className="font-medium text-primary underline underline-offset-2"
                          onClick={() => router.push("/knowledge")}
                        >
                          지식 베이스 페이지에서 만들기
                        </button>
                      </p>
                    ) : (
                      <SelectList
                        items={knowledgeBases.map((kb) => ({
                          key: kb.gateway_arn,
                          title: kb.shared ? `${kb.name} (공용)` : kb.name,
                          subtitle: kb.description,
                        }))}
                        selectedKeys={gatewayArns}
                        onToggle={(key) =>
                          setGatewayArns((prev) => toggle(prev, key))
                        }
                      />
                    )}
                  </Section>

                  {/* Gateways attached by ARN that are not knowledge bases
                      (e.g. the platform gateway). Listed so an edit shows the
                      whole tool set; each can be detached. */}
                  {gatewayArns.some((arn) => !knowledgeBases.some((kb) => kb.gateway_arn === arn)) && (
                    <Section
                      icon={Wrench}
                      title="연결된 게이트웨이"
                      hint="지식 베이스가 아닌 AgentCore 게이트웨이입니다. 저장 시 그대로 유지됩니다."
                    >
                      <SelectRowGroup>
                        {gatewayArns
                          .filter((arn) => !knowledgeBases.some((kb) => kb.gateway_arn === arn))
                          .map((arn) => (
                            <div
                              key={arn}
                              className="flex items-center gap-2 px-3 py-2 text-xs"
                            >
                              <span className="min-w-0 flex-1 truncate font-mono text-xxs">
                                {arn.split("/").pop()}
                              </span>
                              <Button
                                variant="ghost"
                                size="icon-sm"
                                aria-label="게이트웨이 분리"
                                className="text-muted-foreground hover:text-destructive"
                                onClick={() =>
                                  setGatewayArns((prev) => prev.filter((a) => a !== arn))
                                }
                              >
                                <X className="size-3.5" />
                              </Button>
                            </div>
                          ))}
                      </SelectRowGroup>
                    </Section>
                  )}

                  <Section
                    icon={Terminal}
                    title="내장 툴"
                    selectedCount={builtins.length}
                  >
                    <SelectList
                      items={catalog.builtin_tools.map((tool) => ({
                        key: tool,
                        title: BUILTIN_LABELS[tool]?.label || tool,
                        subtitle: BUILTIN_LABELS[tool]?.description,
                      }))}
                      selectedKeys={builtins}
                      onToggle={(key) => setBuiltins((prev) => toggle(prev, key))}
                    />
                  </Section>
                </CardContent>
              </Card>
              )}

              {step === 2 && (
              <Card>
                <CardHeader>
                  <CardTitle>고급 설정</CardTitle>
                  <CardDescription>
                    비워 두면 서버 기본값을 씁니다. 모든 값은 나중에 수정할 수 있습니다
                    {editing ? "" : " (메모리 보존 기간만 생성 시에 정해집니다)"}.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-4">
                  <div className="grid gap-4 sm:grid-cols-3">
                    <div className="grid gap-2">
                      <Label htmlFor="h-max-tokens">최대 출력 토큰</Label>
                      <Input
                        id="h-max-tokens"
                        type="number"
                        min={1}
                        inputMode="numeric"
                        value={maxTokens}
                        onChange={(e) => setMaxTokens(e.target.value)}
                        placeholder="64000"
                      />
                      <p className="text-xxs leading-normal text-muted-foreground">
                        모델 호출 한 번의 출력 상한. Bedrock 기본 4096은 긴 답변을 오류로 끊습니다.
                      </p>
                    </div>
                    <div className="grid gap-2">
                      <Label htmlFor="h-max-iter">최대 반복 횟수</Label>
                      <Input
                        id="h-max-iter"
                        type="number"
                        min={1}
                        inputMode="numeric"
                        value={maxIterations}
                        onChange={(e) => setMaxIterations(e.target.value)}
                        placeholder="75"
                      />
                      <p className="text-xxs leading-normal text-muted-foreground">
                        한 턴에서 모델↔툴 루프를 도는 최대 횟수.
                      </p>
                    </div>
                    <div className="grid gap-2">
                      <Label htmlFor="h-timeout">제한 시간 (초)</Label>
                      <Input
                        id="h-timeout"
                        type="number"
                        min={1}
                        inputMode="numeric"
                        value={timeoutSeconds}
                        onChange={(e) => setTimeoutSeconds(e.target.value)}
                        placeholder="3600"
                      />
                      <p className="text-xxs leading-normal text-muted-foreground">
                        한 턴의 총 실행 시간 상한.
                      </p>
                    </div>
                  </div>

                  {teamOptions.length > 0 && (
                    <div className="grid gap-2">
                      <Label htmlFor="h-team">팀</Label>
                      <select
                        id="h-team"
                        className="h-9 rounded-md border border-input bg-card py-0 pl-3 pr-8 text-sm shadow-xs"
                        value={team}
                        onChange={(e) => setTeam(e.target.value)}
                        disabled={!!editing}
                      >
                        {(isAdmin || myTeams.length === 0) && <option value="">공용 (기본 역할)</option>}
                        {/* A member of several teams must pick one; without this the
                            browser shows the first team while the form sends "". */}
                        {!isAdmin && myTeams.length > 1 && (
                          <option value="" disabled>팀 선택</option>
                        )}
                        {teamOptions.map((t) => (
                          <option key={t} value={t}>{t}</option>
                        ))}
                      </select>
                      <p className="text-xxs leading-normal text-muted-foreground">
                        이 팀의 실행 역할로 동작합니다. 팀 허용 툴 목록이 있으면 그 목록이 우선합니다(관리자만 덮어쓸 수 있음).
                      </p>
                    </div>
                  )}

                  <div className="grid gap-2">
                    <Label htmlFor="h-allowed">허용 툴</Label>
                    <Input
                      id="h-allowed"
                      value={allowedTools}
                      onChange={(e) => setAllowedTools(e.target.value)}
                      placeholder="* (모두 허용)"
                    />
                    <p className="text-xxs leading-normal text-muted-foreground">
                      쉼표로 구분한 툴 이름 허용 목록. 비우면 붙인 툴을 모두 허용합니다.
                    </p>
                  </div>

                  {catalog?.tool_confirmation && (
                    <div className="grid gap-2">
                      <Label htmlFor="h-confirm">실행 전 확인 툴</Label>
                      <Input
                        id="h-confirm"
                        value={confirmTools}
                        onChange={(e) => setConfirmTools(e.target.value)}
                        placeholder="예: @builtin, *___send_mail"
                        disabled={!confirmKnown}
                      />
                      <p className="text-xxs leading-normal text-muted-foreground">
                        {confirmKnown
                          ? "이 툴은 대화 중인 사용자가 허용해야 실행되며, 답을 기다리는 시간도 제한 시간에 포함됩니다."
                          : "지금 설정을 읽지 못했습니다. 저장해도 기존 설정은 그대로 유지됩니다."}
                      </p>
                    </div>
                  )}

                  <div className="grid gap-4 sm:grid-cols-2">
                    <div className="grid gap-2">
                      <Label htmlFor="h-trunc">컨텍스트 잘라내기</Label>
                      <Select
                        value={truncationStrategy}
                        onValueChange={(v) =>
                          setTruncationStrategy(v as TruncationSettings["strategy"])
                        }
                      >
                        <SelectTrigger id="h-trunc">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {TRUNCATION_STRATEGIES.map((option) => (
                            <SelectItem key={option.value} value={option.value}>
                              {option.label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <p className="text-xxs leading-normal text-muted-foreground">
                        {TRUNCATION_STRATEGIES.find((o) => o.value === truncationStrategy)?.hint}
                      </p>
                    </div>
                    {truncationStrategy === "sliding_window" && (
                      <div className="grid gap-2">
                        <Label htmlFor="h-trunc-count">윈도우 (메시지 수)</Label>
                        <Input
                          id="h-trunc-count"
                          type="number"
                          min={1}
                          inputMode="numeric"
                          value={truncationCount}
                          onChange={(e) => setTruncationCount(e.target.value)}
                          placeholder="150"
                        />
                      </div>
                    )}
                  </div>

                  <div className="grid gap-2 sm:max-w-xs">
                    <Label htmlFor="h-mem-expiry">메모리 보존 기간 (일)</Label>
                    <Input
                      id="h-mem-expiry"
                      type="number"
                      min={1}
                      inputMode="numeric"
                      value={memoryExpiryDays}
                      onChange={(e) => setMemoryExpiryDays(e.target.value)}
                      placeholder="365"
                      disabled={!!editing}
                    />
                    <p className="text-xxs leading-normal text-muted-foreground">
                      {editing
                        ? "생성 시에 정해진 값입니다. 바꾸면 대화 메모리가 재생성될 수 있어 수정에서는 보내지 않습니다."
                        : "AgentCore Memory가 대화 이벤트를 보관하는 기간입니다. AWS 기본은 30일이라 365로 고정해 둡니다."}
                    </p>
                  </div>
                </CardContent>
              </Card>
              )}

              {step === 3 && catalog && (
                <Card>
                  <CardHeader>
                    <CardTitle>검토</CardTitle>
                    <CardDescription>
                      {editing
                        ? "저장하면 새 버전이 배포되고, 이 에이전트의 대화는 다음 턴부터 새 정의를 씁니다."
                        : "만들면 레지스트리에 등록되고 바로 대화에 연결됩니다."}
                    </CardDescription>
                  </CardHeader>
                  <CardContent>
                    <dl className="divide-y divide-border border-y border-border">
                      <ReviewRow label="이름">
                        <span className="font-semibold">{name.trim() || "—"}</span>
                        {description.trim() && (
                          <span className="mt-0.5 block text-xs text-muted-foreground">{description.trim()}</span>
                        )}
                      </ReviewRow>
                      <ReviewRow label="모델">
                        {onEndpoint ? (
                          <>
                            <span className="font-mono">{effectiveModelId || "—"}</span>
                            <span className="mt-0.5 block text-xs text-muted-foreground">
                              {endpointName}
                              {selectedEndpoint ? ` · ${PROVIDER_LABELS[selectedEndpoint.provider]} · ${selectedEndpoint.api_base}` : ""}
                            </span>
                          </>
                        ) : (
                          BEDROCK_MODELS.find((m) => m.id === modelId)?.label ?? (modelId || "—")
                        )}
                      </ReviewRow>
                      <ReviewRow label="시스템 프롬프트">
                        {systemPrompt.trim() ? (
                          <span className="line-clamp-3 whitespace-pre-wrap">{systemPrompt.trim()}</span>
                        ) : (
                          <span className="text-muted-foreground">기본값</span>
                        )}
                      </ReviewRow>
                      {registryEnabled && (
                        <ReviewRow label="MCP 서버">
                          {reviewList(catalog.mcp_servers.filter((r) => mcpIds.includes(r.record_id)).map((r) => r.name))}
                        </ReviewRow>
                      )}
                      <ReviewRow label="스킬">
                        {reviewList([
                          ...catalog.skills.filter((r) => skillIds.includes(r.record_id)).map((r) => r.name),
                          ...catalog.bucket_skills.filter((b) => skillBucketUris.includes(b.uri)).map((b) => b.name),
                        ])}
                      </ReviewRow>
                      <ReviewRow label="지식 베이스">
                        {reviewList(knowledgeBases.filter((kb) => gatewayArns.includes(kb.gateway_arn)).map((kb) => kb.name))}
                      </ReviewRow>
                      <ReviewRow label="내장 툴">
                        {reviewList(builtins.map((t) => BUILTIN_LABELS[t]?.label || t))}
                      </ReviewRow>
                      <ReviewRow label="고급 설정">
                        {[
                          maxTokens && `최대 출력 ${maxTokens}`,
                          maxIterations && `반복 ${maxIterations}회`,
                          timeoutSeconds && `제한 ${timeoutSeconds}초`,
                          allowedTools.trim() && `허용 툴 ${splitList(allowedTools).length}개`,
                          confirmTools.trim() && `실행 전 확인 ${splitList(confirmTools).length}개`,
                          team && `팀 ${team}`,
                          memoryExpiryDays && `메모리 ${memoryExpiryDays}일`,
                        ].filter(Boolean).join(" · ") || <span className="text-muted-foreground">서버 기본값</span>}
                      </ReviewRow>
                    </dl>
                  </CardContent>
                </Card>
              )}

              {/* Pinned to the bottom of the scroll area: the tools step is a
                  long list, and the way forward should never scroll away.
                  Offset by PageBody's py-6, which sticky insets respect. */}
              <div className="sticky -bottom-6 z-10 -mx-1 -mb-6 flex items-center gap-2 border-t border-border bg-background/95 px-1 pb-6 pt-3 backdrop-blur">
                {editing && (
                  <Button variant="ghost" disabled={saving} onClick={closeEdit}>
                    취소
                  </Button>
                )}
                <div className="flex-1" />
                {step > 0 && (
                  <Button variant="outline" disabled={saving} onClick={() => goTo(step - 1)}>
                    이전
                  </Button>
                )}
                {step < WIZARD_STEPS.length - 1 ? (
                  <Button disabled={step === 0 && !stepOneValid} onClick={() => goTo(step + 1)}>
                    다음
                  </Button>
                ) : (
                  <Button disabled={saving || !stepOneValid || !catalog} onClick={submit}>
                    {saving && <LoaderCircle className="size-4 animate-spin" />}
                    {saving
                      ? savingPhase ?? (editing ? "하네스를 수정하는 중…" : "하네스를 생성하는 중…")
                      : editing
                        ? "변경 사항 저장"
                        : "에이전트 만들기"}
                  </Button>
                )}
              </div>
            </div>
          )
        )}
      </PageBody>
    </>
  );
}
