import {
  BookText,
  Check,
  KeyRound,
  Languages,
  Layers,
  ListOrdered,
  Loader2,
  LogIn,
  LogOut,
  Plus,
  RefreshCw,
  Save,
  Search,
  Settings,
  Smartphone,
  Trash2,
  WalletCards,
} from "lucide-react";
import { Fragment, useEffect, useState, type ReactNode } from "react";
import { api } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type {
  AddedModel,
  CodexAuth,
  CodexModels,
  CodexRemainingUsage,
  Config,
  GlossaryStrategy,
  LlmBackend,
  OpenRouterProviderCost,
  OpenRouterProviderCosts,
  OptInServiceTier,
  ReasoningEffort,
  ServiceTier,
  Usage,
} from "@/types";
import { Page } from "@/components/Page";
import { useSettings } from "@/hooks/useSettings";
import { useOnServerChange } from "@/state/revision";
import { useStatus } from "@/state/status";
import { formatUsd, UsageSummary } from "./shared";

export function SettingsScreen() {
  const settings = useSettings(useStatus());
  return (
    <SettingsPage
      openrouterApiKey={settings.openrouterApiKey}
      config={settings.config}
      usage={settings.usage}
      saving={settings.saving}
      saveError={settings.saveError}
      onOpenrouterApiKeyChange={settings.setOpenrouterApiKey}
      onConfigChange={settings.updateConfig}
      onSaveConfig={settings.save}
      onResetUsage={settings.resetUsage}
    />
  );
}

export function SettingsPage({
  openrouterApiKey,
  config,
  usage,
  saving,
  saveError,
  onOpenrouterApiKeyChange,
  onConfigChange,
  onSaveConfig,
  onResetUsage,
}: {
  openrouterApiKey: string;
  config: Config;
  usage: Usage;
  saving: boolean;
  saveError: string;
  onOpenrouterApiKeyChange: (value: string) => void;
  onConfigChange: (patch: Partial<Config>) => void;
  onSaveConfig: (patch?: Partial<Config>) => void | Promise<void>;
  onResetUsage: () => void;
}) {
  const [codexAuth, setCodexAuth] = useState<CodexAuth | null>(null);
  const [codexModels, setCodexModels] = useState<CodexModels | null>(null);
  const [codexUsage, setCodexUsage] = useState<CodexRemainingUsage | null>(null);
  const [codexBusy, setCodexBusy] = useState(false);
  const [codexError, setCodexError] = useState("");
  const [deviceCode, setDeviceCode] = useState<{ verificationUrl: string; userCode: string } | null>(null);

  useEffect(() => {
    void loadCodexState();
  }, []);

  // Codex limits drop as translations run. The server caches them, so ask for
  // fresh numbers at most once a minute, and only when something changed.
  useOnServerChange(() => {
    void loadCodexState();
    const fetchedAt = codexUsage?.fetched_at ?? 0;
    if (codexAuth?.signed_in && !codexBusy && Date.now() / 1000 - fetchedAt > 60) {
      api.codexRemainingUsage(true).then(setCodexUsage).catch(() => undefined);
    }
  });

  useEffect(() => {
    if (codexAuth?.status !== "pending") return;
    const timer = window.setInterval(() => { void loadCodexState(); }, 1000);
    return () => window.clearInterval(timer);
  }, [codexAuth?.status]);

  async function loadCodexState() {
    try {
      const auth = await api.codexAuth();
      setCodexAuth(auth);
      if (auth.status !== "pending") setDeviceCode(null);
      if (auth.signed_in) {
        const [models, remaining] = await Promise.allSettled([
          api.codexModels(false),
          api.codexRemainingUsage(false),
        ]);
        if (models.status === "fulfilled") setCodexModels(models.value);
        else setCodexError(errorText(models.reason));
        if (remaining.status === "fulfilled") setCodexUsage(remaining.value);
        else setCodexError(errorText(remaining.reason));
      }
    } catch (caught) {
      setCodexError(errorText(caught));
    }
  }

  async function loginCodex(useDeviceCode: boolean) {
    setCodexBusy(true);
    setCodexError("");
    setDeviceCode(null);
    try {
      const login = await api.codexLogin(useDeviceCode);
      if (login.verification_url && login.user_code) {
        setDeviceCode({ verificationUrl: login.verification_url, userCode: login.user_code });
      } else if (login.auth_url) {
        window.open(login.auth_url, "_blank", "noopener,noreferrer");
      }
      setCodexAuth((current) => ({
        available: current?.available ?? true,
        signed_in: false,
        status: "pending",
        account: null,
        error: "",
      }));
    } catch (caught) {
      setCodexError(errorText(caught));
    } finally {
      setCodexBusy(false);
    }
  }

  async function logoutCodex() {
    setCodexBusy(true);
    setCodexError("");
    try {
      setCodexAuth(await api.codexLogout());
      setCodexModels(null);
      setCodexUsage(null);
      setDeviceCode(null);
    } catch (caught) {
      setCodexError(errorText(caught));
    } finally {
      setCodexBusy(false);
    }
  }

  async function refreshCodexModels() {
    setCodexBusy(true);
    setCodexError("");
    try { setCodexModels(await api.codexModels(true)); }
    catch (caught) { setCodexError(errorText(caught)); }
    finally { setCodexBusy(false); }
  }

  async function refreshCodexUsage() {
    setCodexBusy(true);
    setCodexError("");
    try { setCodexUsage(await api.codexRemainingUsage(true)); }
    catch (caught) { setCodexError(errorText(caught)); }
    finally { setCodexBusy(false); }
  }

  function addModel(model: AddedModel) {
    const added_models = mergeModels(config.added_models, model);
    onConfigChange({ added_models });
    onSaveConfig({ added_models });
  }

  async function selectWorkloadModel(kind: Workload, choice: ModelChoice) {
    const patch: Partial<Config> =
      choice.backend === "openrouter"
        ? {
            [`${kind}_backend`]: "openrouter",
            [`${kind}_model`]: choice.model.model,
            [`${kind}_provider`]: choice.model.provider,
          }
        : { [`${kind}_backend`]: "codex", [`codex_${kind}_model`]: choice.id };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectReasoning(kind: Workload, effort: ReasoningEffort) {
    const key = `${kind}_reasoning_effort` as const;
    const patch: Partial<Config> = { [key]: effort };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectServiceTier(kind: Workload, tier: ServiceTier) {
    const key = `${kind}_service_tier` as const;
    const patch: Partial<Config> = { [key]: tier };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function toggleCodexFastMode(enabled: boolean) {
    const patch: Partial<Config> = { codex_fast_mode: enabled };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function toggleCodexLimitWait(enabled: boolean) {
    const patch: Partial<Config> = { codex_wait_for_limit_reset: enabled };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectGlossaryStrategy(strategy: GlossaryStrategy) {
    const patch: Partial<Config> = { glossary_strategy: strategy };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectTranslationConcurrency(value: number) {
    const patch: Partial<Config> = { translation_concurrency: value };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  /** Moves an added model to another provider, and any step using it along with it. */
  function changeAddedModelProvider(index: number, provider: string) {
    const current = config.added_models[index];
    if (!current || current.provider === provider) return;
    const moved = { model: current.model, provider };
    const others = config.added_models.filter((_, itemIndex) => itemIndex !== index);
    // Already added on that provider: the two entries become one.
    const added_models = others.some((item) => item.model === moved.model && item.provider === provider)
      ? others
      : config.added_models.map((item, itemIndex) => (itemIndex === index ? moved : item));
    const patch: Partial<Config> = { added_models };
    for (const kind of ["glossary", "translation"] as const) {
      if (config[`${kind}_model`] === current.model && config[`${kind}_provider`] === current.provider) {
        patch[`${kind}_provider`] = provider;
      }
    }
    onConfigChange(patch);
    onSaveConfig(patch);
  }

  function removeAddedModel(index: number) {
    const added_models = config.added_models.filter((_, itemIndex) => itemIndex !== index);
    onConfigChange({ added_models });
    onSaveConfig({ added_models });
  }

  const codexSignedIn = Boolean(codexAuth?.signed_in);
  const choices = modelChoices(config);

  function workloadProps(kind: Workload) {
    return {
      kind,
      backend: config[`${kind}_backend`],
      model: config[`${kind}_model`],
      provider: config[`${kind}_provider`],
      codexModel: config[`codex_${kind}_model`],
      reasoningEffort: config[`${kind}_reasoning_effort`],
      serviceTier: config[`${kind}_service_tier`],
      choices,
      codexModels,
      codexSignedIn,
      onSelect: (choice: ModelChoice) => selectWorkloadModel(kind, choice),
      onReasoningChange: (effort: ReasoningEffort) => selectReasoning(kind, effort),
      onServiceTierChange: (tier: ServiceTier) => selectServiceTier(kind, tier),
    };
  }

  return (
    <Page className="grid max-w-4xl gap-4">
        {saveError && (
          <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive p-3 text-sm">
            <p className="min-w-0 flex-1 break-words text-destructive">{saveError}</p>
            <Button type="button" variant="outline" disabled={saving} onClick={() => onSaveConfig()}>Retry saving</Button>
          </div>
        )}
        <div className="mb-2 flex flex-wrap items-end justify-between gap-2">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
            <p className="mt-1 text-sm text-muted-foreground">Connections, models, bulk translation, and usage.</p>
          </div>
          {saving && <p role="status" className="text-sm text-muted-foreground">Saving settings...</p>}
        </div>

        <SettingsSection icon={<KeyRound />} title="Connections">
          <div className="grid gap-1.5">
            <Label htmlFor="openrouter-api-key">OpenRouter API key</Label>
            <div className="flex gap-2">
              <Input
                id="openrouter-api-key"
                type="password"
                value={openrouterApiKey}
                placeholder={config.has_openrouter_api_key ? config.openrouter_api_key_mask : "sk-or-..."}
                autoComplete="off"
                onChange={(event) => onOpenrouterApiKeyChange(event.target.value)}
              />
              <Button type="button" onClick={() => onSaveConfig()} disabled={!openrouterApiKey.trim()}>
                <Save />
                Save key
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              {config.has_openrouter_api_key ? "A key is saved. Enter a new one to replace it." : "No key saved yet."}
            </p>
          </div>

          <div className="grid gap-3 border-t pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-medium">ChatGPT account for Codex</div>
                <div className="text-xs text-muted-foreground">
                  {codexSignedIn
                    ? `${codexAuth?.account?.email || "Connected"} · ${codexAuth?.account?.plan || "Codex"}`
                    : codexAuth?.status === "pending"
                      ? "Waiting for browser sign-in…"
                      : "Not connected. Uses your ChatGPT plan's Codex limits, not OpenAI API credits."}
                </div>
              </div>
              {codexSignedIn ? (
                <Button type="button" variant="outline" onClick={logoutCodex} disabled={codexBusy}>
                  <LogOut /> Sign out
                </Button>
              ) : (
                <div className="flex flex-wrap gap-2">
                  <Button type="button" variant="outline" onClick={() => loginCodex(false)} disabled={codexBusy || codexAuth?.status === "pending"}>
                    {codexBusy || codexAuth?.status === "pending" ? <Loader2 className="animate-spin" /> : <LogIn />}
                    Sign in with ChatGPT
                  </Button>
                  <Button type="button" variant="outline" onClick={() => loginCodex(true)} disabled={codexBusy || codexAuth?.status === "pending"}>
                    {codexBusy || codexAuth?.status === "pending" ? <Loader2 className="animate-spin" /> : <Smartphone />}
                    Use device code
                  </Button>
                </div>
              )}
            </div>
            {!codexSignedIn ? (
              <p className="text-xs text-muted-foreground">
                Sign in with ChatGPT only works when this app is open on the machine you sign in from. Over a
                domain or from another device, use the device code.
              </p>
            ) : null}
            {deviceCode ? (
              <div className="rounded-md border bg-muted/40 p-3 text-sm">
                <p>
                  Visit{" "}
                  <a href={deviceCode.verificationUrl} target="_blank" rel="noopener noreferrer" className="underline">
                    {deviceCode.verificationUrl}
                  </a>{" "}
                  and enter this code:
                </p>
                <p className="mt-1 text-lg font-mono font-semibold tracking-wider">{deviceCode.userCode}</p>
              </div>
            ) : null}
            {codexSignedIn ? (
              <div className="grid gap-2">
                <ToggleRow
                  id="codex-fast-mode-settings"
                  title="Fast mode"
                  description="Supported Codex models run about 1.5× faster and use more ChatGPT credits."
                  checked={config.codex_fast_mode}
                  onChange={(checked) => void toggleCodexFastMode(checked)}
                />
                <ToggleRow
                  id="codex-limit-wait-settings"
                  title="Wait for usage limit reset"
                  description="When a usage limit runs out during bulk translation, pause and resume once it resets instead of failing."
                  checked={config.codex_wait_for_limit_reset}
                  onChange={(checked) => void toggleCodexLimitWait(checked)}
                />
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>
                    {codexModels?.models.length ?? 0} Codex models
                    {codexModels?.fetched_at ? ` · refreshed ${formatTime(codexModels.fetched_at)}` : ""}
                    {codexModels?.stale ? " · stale" : ""}
                  </span>
                  <Button type="button" variant="ghost" size="sm" onClick={refreshCodexModels} disabled={codexBusy}>
                    <RefreshCw className={codexBusy ? "animate-spin" : ""} /> Refresh models
                  </Button>
                </div>
                {codexModels?.error ? <p className="text-xs text-destructive">{codexModels.error}</p> : null}
              </div>
            ) : null}
            {codexError || codexAuth?.error ? <p className="text-xs text-destructive">{codexError || codexAuth?.error}</p> : null}
          </div>
        </SettingsSection>

        <SettingsSection
          icon={<Settings />}
          title="Models"
          description="Each chapter first updates the glossary, then translates with it. Each step can use its own model."
        >
          <div className="grid gap-3 md:grid-cols-2">
            <WorkloadCard
              {...workloadProps("glossary")}
              title="Glossary"
              icon={<BookText />}
              description="Finds names and terms in each chapter."
            />
            <WorkloadCard
              {...workloadProps("translation")}
              title="Translation"
              icon={<Languages />}
              description="Writes the English chapter."
            />
          </div>
        </SettingsSection>

        <SettingsSection
          icon={<Layers />}
          title="OpenRouter models"
          description="Models added here can be picked for either step above."
        >
          <ModelLibrary
            models={config.added_models}
            onAdd={addModel}
            onRemove={removeAddedModel}
            onChangeProvider={changeAddedModelProvider}
          />
        </SettingsSection>

        <SettingsSection icon={<ListOrdered />} title="Bulk translation">
          <div className="grid gap-4 md:grid-cols-2">
            <div className="grid content-start gap-1.5">
              <Label htmlFor="glossary-strategy-settings">Glossary context</Label>
              <Select
                value={config.glossary_strategy}
                onValueChange={(value) => selectGlossaryStrategy(value as GlossaryStrategy)}
              >
                <SelectTrigger id="glossary-strategy-settings" className="w-full bg-background">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="full">Full glossary</SelectItem>
                  <SelectItem value="rolling">Recent 100 chapters</SelectItem>
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                {config.glossary_strategy === "rolling"
                  ? "Sends terms seen in the previous 100 chapters, plus exact returning terms. Rebuilt every 50 chapters."
                  : "Sends the whole glossary with every request."}
              </p>
            </div>
            <div className="grid content-start gap-1.5">
              <Label htmlFor="translation-concurrency-settings">Chapters translating at once</Label>
              <Select
                value={String(config.translation_concurrency)}
                onValueChange={(value) => selectTranslationConcurrency(Number(value))}
              >
                <SelectTrigger id="translation-concurrency-settings" className="w-full bg-background">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {[1, 2, 3, 4, 5, 6, 7, 8].map((value) => (
                    <SelectItem key={value} value={String(value)}>
                      {value === 4 ? "4 (default)" : String(value)}
                    </SelectItem>
                  ))}
                  <SelectItem value="0">No limit</SelectItem>
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                {config.translation_concurrency === 0
                  ? "Each chapter starts translating as soon as its glossary step is done. Pairs well with Flex."
                  : "Glossary steps run one at a time in chapter order; translations overlap up to this many."}
              </p>
            </div>
          </div>
        </SettingsSection>

        {codexSignedIn ? (
          <CodexUsageCard usage={codexUsage} busy={codexBusy} onRefresh={refreshCodexUsage} />
        ) : null}

        <section className="grid gap-3 rounded-xl border bg-card p-4 text-sm">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <WalletCards className="size-4 text-muted-foreground" />
              <h3 className="font-semibold">Token usage</h3>
            </div>
            <Button type="button" variant="outline" size="sm" onClick={onResetUsage}>
              Reset
            </Button>
          </div>
          <UsageSummary usage={usage.total} />
          <CodexApiEstimate estimates={usage.codex_api_estimates} byModel={usage.by_model} />
        </section>
    </Page>
  );
}

function CodexApiEstimate({
  estimates = {},
  byModel,
}: {
  estimates?: Usage["codex_api_estimates"];
  byModel: Usage["by_model"];
}) {
  const models = Object.entries(estimates)
    .map(([model, cost]) => ({ model, cost, tokens: byModel[`codex:${model}`]?.total_tokens ?? 0 }))
    .sort((a, b) => b.tokens - a.tokens || a.model.localeCompare(b.model));
  if (!models.length) return null;
  const priced = models.filter((entry) => entry.cost !== null);
  const subtotal = priced.reduce((sum, entry) => sum + (entry.cost ?? 0), 0);
  const single = models.length === 1 ? models[0].model : null;

  return (
    <div className="grid gap-1 rounded-md border bg-muted/30 p-2">
      <div className="flex items-baseline justify-between gap-2 text-xs font-semibold">
        <span className="min-w-0">
          Estimated Codex cost
          <span className="block font-normal text-muted-foreground">
            {single ? <><span className="wrap-anywhere">{single}</span> · </> : null}
            OpenRouter base rates{priced.length > 0 && priced.length < models.length ? " · priced models only" : ""}
          </span>
        </span>
        <span className={priced.length ? "shrink-0 tabular-nums" : "shrink-0 font-normal text-muted-foreground"}>
          {priced.length ? formatUsd(subtotal) : "No rate"}
        </span>
      </div>
      {single ? null : (
        <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
          {models.map(({ model, cost }) => (
            <Fragment key={model}>
              <span className="wrap-anywhere pl-3">{model}</span>
              <span className="text-right tabular-nums">{cost === null ? "No rate" : formatUsd(cost)}</span>
            </Fragment>
          ))}
        </div>
      )}
    </div>
  );
}

type Workload = "glossary" | "translation";
type ModelChoice = { backend: "openrouter"; model: AddedModel } | { backend: "codex"; id: string };

function SettingsSection({
  icon,
  title,
  description,
  children,
}: {
  icon: ReactNode;
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <section className="grid gap-4 rounded-xl border bg-card p-4">
      <div className="grid gap-0.5">
        <div className="flex items-center gap-2 [&_svg]:size-4 [&_svg]:text-muted-foreground">
          {icon}
          <h3 className="text-sm font-semibold">{title}</h3>
        </div>
        {description ? <p className="text-xs text-muted-foreground">{description}</p> : null}
      </div>
      {children}
    </section>
  );
}

function ToggleRow({
  id,
  title,
  description,
  checked,
  onChange,
}: {
  id: string;
  title: string;
  description: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label htmlFor={id} className="flex cursor-pointer items-start gap-3 rounded-md border p-3 hover:bg-muted/40">
      <input
        id={id}
        type="checkbox"
        className="mt-0.5 size-4 accent-foreground"
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="grid gap-0.5">
        <span className="text-sm font-medium">{title}</span>
        <span className="text-xs text-muted-foreground">{description}</span>
      </span>
    </label>
  );
}

/** A row of mutually exclusive buttons, for a choice small enough to show every option. */
function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string; warning?: boolean }[];
  onChange: (value: T) => void;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex w-full rounded-lg border bg-muted/40 p-0.5">
      {options.map((option) => {
        const selected = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => { if (!selected) onChange(option.value); }}
            className={[
              "h-7 min-w-0 flex-1 truncate rounded-md px-2 text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
              selected ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
              option.warning ? "text-destructive" : "",
            ].join(" ")}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

const REASONING_OPTIONS: { value: ReasoningEffort; label: string }[] = [
  { value: "none", label: "None" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
];

function WorkloadCard({
  kind,
  title,
  icon,
  description,
  backend,
  model,
  provider,
  choices,
  codexModel,
  codexModels,
  codexSignedIn,
  reasoningEffort,
  serviceTier,
  onSelect,
  onReasoningChange,
  onServiceTierChange,
}: {
  kind: Workload;
  title: string;
  icon: ReactNode;
  description: string;
  backend: LlmBackend;
  model: string;
  provider: string;
  choices: AddedModel[];
  codexModel: string;
  codexModels: CodexModels | null;
  codexSignedIn: boolean;
  reasoningEffort: ReasoningEffort;
  serviceTier: ServiceTier;
  onSelect: (choice: ModelChoice) => void;
  onReasoningChange: (effort: ReasoningEffort) => void;
  onServiceTierChange: (tier: ServiceTier) => void;
}) {
  return (
    <div className="grid content-start gap-4 rounded-lg border p-3">
      <div className="flex items-start gap-2">
        <div className="mt-0.5 [&_svg]:size-4 [&_svg]:text-muted-foreground">{icon}</div>
        <div>
          <div className="text-sm font-semibold">{title}</div>
          <div className="text-xs text-muted-foreground">{description}</div>
        </div>
      </div>
      <ModelPicker
        kind={kind}
        title={title}
        backend={backend}
        model={model}
        provider={provider}
        choices={choices}
        codexModel={codexModel}
        codexModels={codexModels}
        codexSignedIn={codexSignedIn}
        onSelect={onSelect}
      />
      <div className="grid gap-1.5">
        <Label>Reasoning</Label>
        <Segmented
          label={`${title} reasoning`}
          value={reasoningEffort}
          options={REASONING_OPTIONS}
          onChange={onReasoningChange}
        />
      </div>
      {backend === "openrouter" && model ? (
        <ServiceTierPicker
          title={title}
          model={model}
          provider={provider}
          serviceTier={serviceTier}
          onChange={onServiceTierChange}
        />
      ) : null}
    </div>
  );
}

/** One picker for every model a step can use: added OpenRouter models and Codex models. */
function ModelPicker({
  kind,
  title,
  backend,
  model,
  provider,
  choices,
  codexModel,
  codexModels,
  codexSignedIn,
  onSelect,
}: {
  kind: Workload;
  title: string;
  backend: LlmBackend;
  model: string;
  provider: string;
  choices: AddedModel[];
  codexModel: string;
  codexModels: CodexModels | null;
  codexSignedIn: boolean;
  onSelect: (choice: ModelChoice) => void;
}) {
  const codexList = codexSignedIn ? codexModels?.models ?? [] : [];
  const openrouterIndex = choices.findIndex((item) => item.model === model && item.provider === provider);
  const codexAvailable = codexList.some((item) => item.id === codexModel);
  const value =
    backend === "codex"
      ? codexAvailable ? `codex:${codexModel}` : codexModel ? "codex-missing" : ""
      : openrouterIndex >= 0 ? `openrouter:${openrouterIndex}` : "";
  const id = `${kind}-model-settings`;

  function change(next: string) {
    if (next.startsWith("openrouter:")) {
      const selected = choices[Number(next.slice("openrouter:".length))];
      if (selected) onSelect({ backend: "openrouter", model: selected });
    } else if (next.startsWith("codex:")) {
      onSelect({ backend: "codex", id: next.slice("codex:".length) });
    }
  }

  let hint: { text: string; error?: boolean } | null = null;
  if (value === "codex-missing") hint = { text: "This Codex model is no longer offered. Refresh models and pick another.", error: true };
  else if (!value && !choices.length && !codexList.length) hint = { text: "Add an OpenRouter model below, or sign in with ChatGPT for Codex models." };
  else if (!value) hint = { text: `Choose a model for the ${title.toLowerCase()} step.`, error: true };

  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>Model</Label>
      <Select value={value} onValueChange={change}>
        <SelectTrigger id={id} className="w-full bg-background">
          <SelectValue placeholder="Choose a model" />
        </SelectTrigger>
        <SelectContent>
          {value === "codex-missing" ? (
            <SelectItem value="codex-missing" disabled>{codexModel} (unavailable)</SelectItem>
          ) : null}
          <SelectGroup>
            <SelectLabel>OpenRouter</SelectLabel>
            {choices.length ? (
              choices.map((item, index) => (
                <SelectItem key={`${item.provider}:${item.model}`} value={`openrouter:${index}`}>
                  <span className="truncate">{item.model}</span>
                  <span className="text-muted-foreground">{item.provider}</span>
                </SelectItem>
              ))
            ) : (
              <SelectItem value="openrouter-none" disabled>No models added yet</SelectItem>
            )}
          </SelectGroup>
          <SelectSeparator />
          <SelectGroup>
            <SelectLabel>ChatGPT / Codex</SelectLabel>
            {codexList.length ? (
              codexList.map((item) => (
                <SelectItem key={item.id} value={`codex:${item.id}`}>{item.name}</SelectItem>
              ))
            ) : (
              <SelectItem value="codex-none" disabled>
                {codexSignedIn ? "No Codex models loaded" : "Sign in with ChatGPT to use these"}
              </SelectItem>
            )}
          </SelectGroup>
        </SelectContent>
      </Select>
      {hint ? <p className={`text-xs ${hint.error ? "text-destructive" : "text-muted-foreground"}`}>{hint.text}</p> : null}
    </div>
  );
}

const SERVICE_TIER_NAMES: Record<ServiceTier, string> = { default: "Default", flex: "Flex", priority: "Fast" };

type TierAvailability =
  | { status: "loading" }
  | { status: "ready"; tiers: OptInServiceTier[] }
  | { status: "error"; error: string };

// One endpoints request per model while the page is open, shared by every picker.
const providerRequests = new Map<string, Promise<OpenRouterProviderCosts>>();

function modelProviderCosts(model: string, refresh = false) {
  let request = refresh ? undefined : providerRequests.get(model);
  if (!request) {
    request = api.openrouterProviderCosts(model);
    providerRequests.set(model, request);
    request.catch(() => providerRequests.delete(model));
  }
  return request;
}

function modelProviders(model: string, refresh = false) {
  return modelProviderCosts(model, refresh).then((costs) => costs.providers);
}

/** The estimated cost per chapter of one added model on its provider, once loaded. */
function useProviderCost(model: string, provider: string) {
  const [cost, setCost] = useState<OpenRouterProviderCost | null>(null);
  useEffect(() => {
    let active = true;
    setCost(null);
    modelProviders(model)
      .then((providers) => { if (active) setCost(providers.find((item) => item.provider === provider) ?? null); })
      .catch(() => undefined);
    return () => { active = false; };
  }, [model, provider]);
  return cost;
}

const HIDE_FP4_STORAGE_KEY = "novel-translator:hide-fp4-providers";
const ESTIMATE_CHAPTERS = 100;
const PROVIDERS_SHOWN = 10;

function readHideFp4() {
  try {
    return localStorage.getItem(HIDE_FP4_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}

function writeHideFp4(hide: boolean) {
  try {
    localStorage.setItem(HIDE_FP4_STORAGE_KEY, hide ? "1" : "0");
  } catch {
    // Storage can be unavailable; the toggle then lasts until the page closes.
  }
}

function isFp4(quantization: string) {
  return /fp4/i.test(quantization);
}

/** "$0.15" for the estimated cost of ESTIMATE_CHAPTERS chapters. */
function formatEstimate(costPerChapter: number) {
  const total = costPerChapter * ESTIMATE_CHAPTERS;
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: total < 0.1 ? 3 : 2,
  }).format(total);
}

/** " · $0.15 now, $0.30 at peak" for a provider whose price changes by time of day. */
function scheduleCostText(cost: OpenRouterProviderCost) {
  if (!cost.cost_range || cost.cost_per_chapter === null) return "";
  const [low, high] = cost.cost_range;
  const now = cost.cost_per_chapter;
  const near = (a: number, b: number) => Math.abs(a - b) <= Math.max(a, b) * 1e-6;
  if (near(now, low)) return ` · ${formatEstimate(low)} now, ${formatEstimate(high)} at peak`;
  if (near(now, high)) return ` · ${formatEstimate(high)} now, ${formatEstimate(low)} off-peak`;
  return ` · ${formatEstimate(now)} now, ${formatEstimate(low)}–${formatEstimate(high)} over the week`;
}

function basisText(basis: OpenRouterProviderCosts["basis"]) {
  if (basis.source === "none") return "No translation history yet, so costs cannot be estimated. Prices are per token.";
  const chapters = `${basis.chapters} chapter${basis.chapters === 1 ? "" : "s"}`;
  const cache = basis.cache_hit_rate !== null ? `, ${Math.round(basis.cache_hit_rate * 100)}% of prompt tokens cached` : "";
  if (basis.source === "model") return `Estimated from your last ${chapters} with this model${cache}.`;
  return `Estimated from your last ${chapters} on ${basis.models.join(", ")}${cache}. This model counts tokens differently, so totals are rough; the order holds.`;
}

/** The opt-in tiers OpenRouter lists for this model from this provider. */
function useAvailableTiers(model: string, provider: string): TierAvailability {
  const [availability, setAvailability] = useState<TierAvailability>({ status: "loading" });
  useEffect(() => {
    let active = true;
    setAvailability({ status: "loading" });
    modelProviders(model)
      .then((providers) => {
        if (!active) return;
        const tiers = providers.find((item) => item.provider === provider)?.service_tiers ?? [];
        setAvailability({ status: "ready", tiers });
      })
      .catch((error) => { if (active) setAvailability({ status: "error", error: errorText(error) }); });
    return () => { active = false; };
  }, [model, provider]);
  return availability;
}

function ServiceTierPicker({
  title,
  model,
  provider,
  serviceTier,
  onChange,
}: {
  title: string;
  model: string;
  provider: string;
  serviceTier: ServiceTier;
  onChange: (tier: ServiceTier) => void;
}) {
  const availability = useAvailableTiers(model, provider);
  const available: ServiceTier[] = availability.status === "ready" ? availability.tiers : [];
  // A saved tier stays visible until changed, even if this provider stops offering it.
  const offered = serviceTier === "default" || available.includes(serviceTier);
  const tiers: ServiceTier[] = ["default", ...available];
  if (!offered) tiers.push(serviceTier);

  let hint: { text: string; error?: boolean } | null = null;
  if (availability.status === "loading") hint = { text: `Checking which tiers ${provider} offers...` };
  else if (availability.status === "error") hint = { text: `Could not check tiers: ${availability.error}`, error: true };
  else if (!offered) hint = { text: `${provider} does not offer ${SERVICE_TIER_NAMES[serviceTier]} for this model, so requests run at the default tier.`, error: true };
  else if (serviceTier === "flex") hint = { text: "About half price. Replies can be slower; the app waits up to 30 minutes when capacity is short." };
  else if (serviceTier === "priority") hint = { text: "Faster replies at a higher price." };
  else if (available.length) hint = { text: `${provider} also offers ${available.map((tier) => SERVICE_TIER_NAMES[tier]).join(" and ")} for this model.` };

  if (availability.status === "ready" && available.length === 0 && offered) {
    return (
      <div className="grid gap-1.5">
        <Label>Service tier</Label>
        <p className="text-xs text-muted-foreground">Default only: {provider} has no Flex or Fast tier for this model.</p>
      </div>
    );
  }
  return (
    <div className="grid gap-1.5">
      <Label>Service tier</Label>
      <Segmented
        label={`${title} service tier`}
        value={serviceTier}
        options={tiers.map((tier) => ({
          value: tier,
          label: SERVICE_TIER_NAMES[tier],
          warning: tier !== "default" && !available.includes(tier),
        }))}
        onChange={onChange}
      />
      {hint ? <p className={`text-xs ${hint.error ? "text-destructive" : "text-muted-foreground"}`}>{hint.text}</p> : null}
    </div>
  );
}

function TierBadges({ tiers }: { tiers: OptInServiceTier[] }) {
  return (
    <>
      {tiers.map((tier) => (
        <Badge key={tier} variant="outline" className="text-muted-foreground">{SERVICE_TIER_NAMES[tier]}</Badge>
      ))}
    </>
  );
}

/** Tier badges for an added model, from the same cached request the pickers use. */
function AddedModelTiers({ model, provider }: { model: string; provider: string }) {
  const availability = useAvailableTiers(model, provider);
  return availability.status === "ready" ? <TierBadges tiers={availability.tiers} /> : null;
}

/** Switches an added model's provider; the choices are cheapest first, with their estimated cost. */
function AddedModelProviderPicker({
  model,
  provider,
  onChange,
}: {
  model: string;
  provider: string;
  onChange: (provider: string) => void;
}) {
  const [providers, setProviders] = useState<OpenRouterProviderCost[] | null>(null);
  useEffect(() => {
    let active = true;
    setProviders(null);
    modelProviders(model)
      .then((items) => { if (active) setProviders(items); })
      .catch(() => { if (active) setProviders([]); });
    return () => { active = false; };
  }, [model]);
  const options = providers ?? [];
  const listed = options.some((item) => item.provider === provider);
  return (
    <Select value={provider} onValueChange={onChange} disabled={!options.length}>
      <SelectTrigger size="sm" className="max-w-56 bg-background" aria-label={`Provider for ${model}`}>
        <SelectValue>{provider}</SelectValue>
      </SelectTrigger>
      <SelectContent>
        {listed ? null : <SelectItem value={provider}>{provider}</SelectItem>}
        {options.map((item) => (
          <SelectItem key={item.provider} value={item.provider}>
            <span className="truncate">{item.provider}</span>
            <span className={isFp4(item.quantization) ? "text-destructive" : "text-muted-foreground"}>{item.quantization === "unknown" ? "quant ?" : item.quantization}</span>
            {item.cost_per_chapter !== null ? (
              <span className="text-muted-foreground tabular-nums">{formatEstimate(item.cost_per_chapter)}</span>
            ) : null}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function AddedModelCost({ model, provider }: { model: string; provider: string }) {
  const cost = useProviderCost(model, provider);
  if (!cost) return null;
  return (
    <>
      <QuantizationBadge quantization={cost.quantization} />
      {cost.cost_per_chapter !== null ? <CostLabel cost={cost} /> : null}
    </>
  );
}

function QuantizationBadge({ quantization }: { quantization: string }) {
  if (!quantization || quantization === "unknown") {
    return <Badge variant="outline" className="text-muted-foreground" title="The provider does not say how the model is quantized">quant ?</Badge>;
  }
  return (
    <Badge variant={isFp4(quantization) ? "destructive" : "outline"} className={isFp4(quantization) ? "" : "text-muted-foreground"}>
      {quantization}
    </Badge>
  );
}

function CostLabel({ cost }: { cost: OpenRouterProviderCost }) {
  if (cost.cost_per_chapter === null) return <span className="text-xs text-muted-foreground">No price</span>;
  const own = cost.estimate_source === "provider"
    ? `From your ${cost.provider_chapters} chapters on this provider`
    : "From your past usage";
  return (
    <span className="whitespace-nowrap text-xs tabular-nums" title={`${own}. Estimated cost of ${ESTIMATE_CHAPTERS} chapters at current prices.`}>
      <span className="font-medium">{formatEstimate(cost.cost_per_chapter)}</span>
      <span className="text-muted-foreground"> / {ESTIMATE_CHAPTERS} ch</span>
    </span>
  );
}

/** The added OpenRouter models, and a search that adds a model with one click per provider. */
function ModelLibrary({
  models,
  onAdd,
  onRemove,
  onChangeProvider,
}: {
  models: AddedModel[];
  onAdd: (model: AddedModel) => void;
  onRemove: (index: number) => void;
  onChangeProvider: (index: number, provider: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [results, setResults] = useState<OpenRouterProviderCosts | null>(null);
  const [hideFp4, setHideFp4] = useState(readHideFp4);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function search() {
    const model = query.trim();
    if (!model) return;
    setError("");
    setLoading(true);
    try {
      const costs = await modelProviderCosts(model, true);
      setSearched(model);
      setResults(costs);
      if (!costs.providers.length) setError(`OpenRouter has no providers for ${model}. Check the model ID.`);
    } catch (caught) {
      setResults(null);
      setError(errorText(caught));
    } finally {
      setLoading(false);
    }
  }

  const isAdded = (provider: string) =>
    models.some((item) => item.model === searched && item.provider === provider);

  return (
    <div className="grid gap-4">
      {models.length ? (
        <ul className="grid divide-y rounded-lg border">
          {models.map((item, index) => (
            <li key={`${item.provider}:${item.model}`} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5 px-3 py-2 text-sm">
              <span className="min-w-0 flex-1 truncate font-medium" title={item.model}>{item.model}</span>
              {/* On phones the remove button stays beside the name and the details wrap below. */}
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="sm:order-last"
                onClick={() => onRemove(index)}
                aria-label={`Remove ${item.model} (${item.provider})`}
                title="Remove model"
              >
                <Trash2 />
              </Button>
              <div className="flex min-w-0 basis-full flex-wrap items-center gap-2 sm:basis-auto">
                <AddedModelProviderPicker
                  model={item.model}
                  provider={item.provider}
                  onChange={(provider) => onChangeProvider(index, provider)}
                />
                <AddedModelTiers model={item.model} provider={item.provider} />
                <AddedModelCost model={item.model} provider={item.provider} />
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">
          No OpenRouter models yet. Look one up below to add it.
        </p>
      )}

      <form
        className="grid gap-1.5"
        onSubmit={(event) => { event.preventDefault(); void search(); }}
      >
        <Label htmlFor="new-model-settings">Add a model</Label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input
            id="new-model-settings"
            value={query}
            placeholder="Model ID, e.g. openai/gpt-5-mini"
            autoComplete="off"
            onChange={(event) => setQuery(event.target.value)}
          />
          <Button type="submit" variant="outline" disabled={loading || !query.trim()}>
            {loading ? <Loader2 className="animate-spin" /> : <Search />}
            Find providers
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">Copy the ID from the model's page on openrouter.ai.</p>
      </form>

      {error ? <p className="text-xs text-destructive">{error}</p> : null}
      {results?.providers.length ? (
        <ProviderResults
          model={searched}
          results={results}
          hideFp4={hideFp4}
          onHideFp4Change={(hide) => { setHideFp4(hide); writeHideFp4(hide); }}
          isAdded={isAdded}
          onAdd={(provider) => onAdd({ model: searched, provider })}
        />
      ) : null}
    </div>
  );
}

/** A model's providers, cheapest first by estimated cost per chapter. */
function ProviderResults({
  model,
  results,
  hideFp4,
  onHideFp4Change,
  isAdded,
  onAdd,
}: {
  model: string;
  results: OpenRouterProviderCosts;
  hideFp4: boolean;
  onHideFp4Change: (hide: boolean) => void;
  isAdded: (provider: string) => boolean;
  onAdd: (provider: string) => void;
}) {
  const fp4Count = results.providers.filter((item) => isFp4(item.quantization)).length;
  const [showAll, setShowAll] = useState(false);
  const matching = hideFp4 ? results.providers.filter((item) => !isFp4(item.quantization)) : results.providers;
  const shown = showAll ? matching : matching.slice(0, PROVIDERS_SHOWN);
  const cheapest = matching.find((item) => item.cost_per_chapter !== null)?.provider;
  return (
    <div className="grid gap-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>
          Providers for <span className="font-medium text-foreground">{model}</span>, cheapest first
        </span>
        {fp4Count ? (
          <label className="flex cursor-pointer items-center gap-1.5">
            <input
              type="checkbox"
              className="size-3.5 accent-primary"
              checked={hideFp4}
              onChange={(event) => onHideFp4Change(event.target.checked)}
            />
            Hide fp4 ({fp4Count})
          </label>
        ) : null}
      </div>
      <ul className="grid divide-y rounded-lg border">
        {shown.map((item) => {
          const added = isAdded(item.provider);
          return (
            <li key={item.provider} className="grid gap-1 px-3 py-2 text-sm">
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5">
                <span className="min-w-0 flex-1 truncate">
                  <span className="font-medium">{item.provider}</span>
                  {item.name && item.name !== item.provider ? (
                    <span className="text-muted-foreground"> · {item.name}</span>
                  ) : null}
                </span>
                <Button
                  type="button"
                  variant={added ? "ghost" : "outline"}
                  size="sm"
                  className="sm:order-last"
                  disabled={added}
                  onClick={() => onAdd(item.provider)}
                >
                  {added ? <Check /> : <Plus />}
                  {added ? "Added" : "Add"}
                </Button>
                <div className="flex min-w-0 basis-full flex-wrap items-center gap-2 sm:basis-auto">
                  {item.provider === cheapest ? (
                    <Badge variant="outline" className="border-success/40 text-success">Cheapest</Badge>
                  ) : null}
                  <QuantizationBadge quantization={item.quantization} />
                  {item.spot ? (
                    <Badge variant="outline" className="text-muted-foreground" title="Spot capacity is cheaper but can be withdrawn, so requests may fail or queue">Spot</Badge>
                  ) : null}
                  <TierBadges tiers={item.service_tiers} />
                  <CostLabel cost={item} />
                </div>
              </div>
              {item.price_note || item.estimate_source === "provider" ? (
                <div className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                  {item.price_note ? (
                    <span className="text-warning">
                      Price {item.price_note}{scheduleCostText(item)}
                    </span>
                  ) : null}
                  {item.estimate_source === "provider" ? (
                    <span>
                      From your {item.provider_chapters} chapters here
                      {item.provider_cache_hit_rate !== null ? `, ${Math.round(item.provider_cache_hit_rate * 100)}% cached` : ""}
                    </span>
                  ) : null}
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      {matching.length > PROVIDERS_SHOWN ? (
        <Button type="button" variant="ghost" size="sm" className="justify-self-start" onClick={() => setShowAll(!showAll)}>
          {showAll ? "Show the cheapest only" : `Show all ${matching.length} providers`}
        </Button>
      ) : null}
      <p className="text-xs text-muted-foreground">{basisText(results.basis)}</p>
    </div>
  );
}

function CodexUsageCard({ usage, busy, onRefresh }: { usage: CodexRemainingUsage | null; busy: boolean; onRefresh: () => void }) {
  return (
    <section className="grid gap-3 rounded-xl border bg-card p-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2"><WalletCards className="size-4 text-muted-foreground" /><h3 className="font-semibold">Codex usage remaining</h3></div>
        <Button type="button" variant="outline" size="sm" onClick={onRefresh} disabled={busy}>
          <RefreshCw className={busy ? "animate-spin" : ""} /> Refresh usage
        </Button>
      </div>
      {usage?.available ? (
        <div className="grid gap-3">
          <UsageWindow label="Primary limit" value={usage.primary} />
          {usage.secondary ? <UsageWindow label="Secondary limit" value={usage.secondary} /> : null}
          {usage.individual_limit ? <div className="text-xs">Monthly limit: {usage.individual_limit.remainingPercent}% remaining</div> : null}
          {usage.credits ? <div className="text-xs">Credits: {usage.credits.unlimited ? "Unlimited" : usage.credits.balance ?? (usage.credits.hasCredits ? "Available" : "None")}</div> : null}
          {usage.rate_limit_reached_type ? <p className="text-xs text-destructive">Limit reached: {usage.rate_limit_reached_type}</p> : null}
        </div>
      ) : <p className="text-xs text-muted-foreground">Usage information unavailable.</p>}
      <div className="text-xs text-muted-foreground">
        {usage?.fetched_at ? `Last refreshed ${formatTime(usage.fetched_at)}${usage.stale ? " · stale" : ""}` : "Not refreshed yet"}
      </div>
      {usage?.error ? <p className="text-xs text-destructive">{usage.error}</p> : null}
    </section>
  );
}

function UsageWindow({ label, value }: { label: string; value: CodexRemainingUsage["primary"] }) {
  if (!value) return null;
  return (
    <div className="grid gap-1">
      <div className="flex justify-between gap-2 text-xs"><span>{label}</span><span className="font-medium">{value.remaining_percent}% remaining</span></div>
      <div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full bg-success" style={{ width: `${value.remaining_percent}%` }} /></div>
      <div className="text-xs text-muted-foreground">
        {value.window_duration_mins ? `${formatDuration(value.window_duration_mins)} window` : "Quota window"}
        {value.resets_at ? ` · resets ${formatTime(value.resets_at)}` : ""}
      </div>
    </div>
  );
}

function mergeModels(models: AddedModel[], model: AddedModel) {
  if (models.some((item) => item.model === model.model && item.provider === model.provider)) {
    return models;
  }
  return [...models, model];
}

function modelChoices(config: Config) {
  return config.added_models.reduce<AddedModel[]>((items, model) => {
    return mergeModels(items, model);
  }, []);
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function formatTime(timestamp: number) {
  return new Date(timestamp * 1000).toLocaleString();
}

function formatDuration(minutes: number) {
  if (minutes % (7 * 24 * 60) === 0) return `${minutes / (7 * 24 * 60)} week`;
  if (minutes % (24 * 60) === 0) return `${minutes / (24 * 60)} day`;
  if (minutes % 60 === 0) return `${minutes / 60} hour`;
  return `${minutes} minute`;
}
