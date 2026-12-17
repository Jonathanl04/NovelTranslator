import { KeyRound, Loader2, LogIn, LogOut, Plus, RefreshCw, Save, Settings, Smartphone, Trash2, WalletCards } from "lucide-react";
import { Fragment, useEffect, useState } from "react";
import { api } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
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
  OpenRouterProvider,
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
  const [newModel, setNewModel] = useState("");
  const [newProvider, setNewProvider] = useState("");
  const [newProviders, setNewProviders] = useState<OpenRouterProvider[]>([]);
  const [loadingProviders, setLoadingProviders] = useState(false);
  const [providerError, setProviderError] = useState("");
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

  async function loadProviders() {
    if (!newModel.trim()) {
      setProviderError("Enter a model before loading providers.");
      return;
    }
    setProviderError("");
    setLoadingProviders(true);
    try {
      const nextProviders = await api.openrouterProviders(newModel.trim());
      setNewProviders(nextProviders);
      if (nextProviders.length === 1) {
        setNewProvider(nextProviders[0].provider);
      }
      if (nextProviders.length === 0) {
        setProviderError("No providers returned for that model.");
      }
    } catch (caught) {
      setProviderError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLoadingProviders(false);
    }
  }

  function addCurrentModel() {
    const model = newModel.trim();
    const provider = newProvider.trim();
    if (!model || !provider) return;
    const added_models = mergeModels(config.added_models, { model, provider });
    onConfigChange({ added_models });
    onSaveConfig({ added_models });
    setNewModel("");
    setNewProvider("");
    setNewProviders([]);
  }

  function selectModel(kind: "glossary" | "translation", indexValue: string) {
    const selected = modelChoices(config)[Number(indexValue)];
    if (!selected) return;
    const patch =
      kind === "glossary"
        ? { glossary_model: selected.model, glossary_provider: selected.provider }
        : { translation_model: selected.model, translation_provider: selected.provider };
    onConfigChange(patch);
    onSaveConfig(patch);
  }

  async function selectBackend(kind: "glossary" | "translation", backend: LlmBackend) {
    const backendKey = `${kind}_backend` as const;
    const codexModelKey = `codex_${kind}_model` as const;
    const patch: Partial<Config> = { [backendKey]: backend };
    if (backend === "codex" && !config[codexModelKey]) {
      const selected = codexModels?.models.find((model) => model.is_default) ?? codexModels?.models[0];
      if (!selected) return;
      patch[codexModelKey] = selected.id;
    }
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectCodexModel(kind: "glossary" | "translation", model: string) {
    const key = `codex_${kind}_model` as const;
    const patch: Partial<Config> = { [key]: model };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectReasoning(kind: "glossary" | "translation", effort: ReasoningEffort) {
    const key = `${kind}_reasoning_effort` as const;
    const patch: Partial<Config> = { [key]: effort };
    onConfigChange(patch);
    await onSaveConfig(patch);
  }

  async function selectServiceTier(kind: "glossary" | "translation", tier: ServiceTier) {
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

  function removeAddedModel(index: number) {
    const added_models = config.added_models.filter((_, itemIndex) => itemIndex !== index);
    onConfigChange({ added_models });
    onSaveConfig({ added_models });
  }

  return (
    <Page className="grid max-w-4xl gap-4">
        {saving && <p role="status" className="text-sm text-muted-foreground">Saving settings...</p>}
        {saveError && (
          <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive p-3 text-sm">
            <p className="min-w-0 flex-1 break-words text-destructive">{saveError}</p>
            <Button type="button" variant="outline" disabled={saving} onClick={() => onSaveConfig()}>Retry saving</Button>
          </div>
        )}
        <div className="mb-2">
          <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
          <p className="mt-1 text-sm text-muted-foreground">API key, models, and token usage.</p>
        </div>

        <section className="grid gap-3 rounded-xl border bg-card p-4">
          <div className="flex items-center gap-2">
            <KeyRound className="size-4 text-muted-foreground" />
            <h3 className="text-sm font-semibold">API keys</h3>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="openrouter-api-key">OpenRouter API key</Label>
            <Input
              id="openrouter-api-key"
              type="password"
              value={openrouterApiKey}
              placeholder={config.has_openrouter_api_key ? config.openrouter_api_key_mask : ""}
              autoComplete="off"
              onChange={(event) => onOpenrouterApiKeyChange(event.target.value)}
            />
          </div>
          <div>
            <Button type="button" onClick={() => onSaveConfig()}>
              <Save />
              Save API Key
            </Button>
          </div>
          <div className="mt-1 grid gap-2 border-t pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-sm font-medium">ChatGPT account for Codex</div>
                <div className="text-xs text-muted-foreground">
                  {codexAuth?.signed_in
                    ? `${codexAuth.account?.email || "Connected"} · ${codexAuth.account?.plan || "Codex"}`
                    : codexAuth?.status === "pending"
                      ? "Waiting for browser sign-in…"
                      : "Not connected"}
                </div>
              </div>
              {codexAuth?.signed_in ? (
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
                    Sign in with device code
                  </Button>
                </div>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              Uses Codex subscription limits, not general OpenAI API credits. Credentials remain in Codex's user store.
              The ChatGPT button opens a browser popup that redirects to localhost, so it only works when this app is
              open on the same machine you're signing in from. If you access this app over a domain or from another
              device, use the device code instead — it works from any browser, anywhere.
            </p>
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
            {codexError || codexAuth?.error ? <p className="text-xs text-destructive">{codexError || codexAuth?.error}</p> : null}
          </div>
        </section>

        <section className="grid gap-3 rounded-xl border bg-card p-4">
          <div className="flex items-center gap-2">
            <Settings className="size-4 text-muted-foreground" />
            <h3 className="text-sm font-semibold">Models</h3>
          </div>
          {codexAuth?.signed_in ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-2 text-xs">
                <span className="text-muted-foreground">
                  {codexModels?.models.length ?? 0} Codex models
                  {codexModels?.fetched_at ? ` · refreshed ${formatTime(codexModels.fetched_at)}` : ""}
                  {codexModels?.stale ? " · stale" : ""}
                </span>
                <Button type="button" variant="outline" size="sm" onClick={refreshCodexModels} disabled={codexBusy}>
                  <RefreshCw className={codexBusy ? "animate-spin" : ""} /> Refresh models
                </Button>
                {codexModels?.error ? <p className="w-full text-destructive">{codexModels.error}</p> : null}
              </div>
              <label htmlFor="codex-fast-mode-settings" className="flex items-start gap-3 rounded-md border p-3">
                <input
                  id="codex-fast-mode-settings"
                  type="checkbox"
                  className="mt-0.5 size-4 accent-foreground"
                  checked={config.codex_fast_mode}
                  onChange={(event) => void toggleCodexFastMode(event.target.checked)}
                />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">Fast mode</span>
                  <span className="text-xs text-muted-foreground">
                    Supported Codex models run about 1.5× faster and consume more ChatGPT credits.
                  </span>
                </span>
              </label>
              <label htmlFor="codex-limit-wait-settings" className="flex items-start gap-3 rounded-md border p-3">
                <input
                  id="codex-limit-wait-settings"
                  type="checkbox"
                  className="mt-0.5 size-4 accent-foreground"
                  checked={config.codex_wait_for_limit_reset}
                  onChange={(event) => void toggleCodexLimitWait(event.target.checked)}
                />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">Wait for usage limit reset</span>
                  <span className="text-xs text-muted-foreground">
                    When a ChatGPT usage limit runs out during bulk translation, pause the queue and resume
                    automatically once it resets instead of stopping with a failure.
                  </span>
                </span>
              </label>
            </>
          ) : null}
          <div className="grid gap-3 md:grid-cols-2">
            <WorkloadModelEditor
              kind="glossary"
              title="Glossary model"
              backend={config.glossary_backend}
              model={config.glossary_model}
              provider={config.glossary_provider}
              choices={modelChoices(config)}
              codexModel={config.codex_glossary_model}
              codexModels={codexModels}
              codexSignedIn={Boolean(codexAuth?.signed_in)}
              reasoningEffort={config.glossary_reasoning_effort}
              serviceTier={config.glossary_service_tier}
              onBackendChange={(backend) => selectBackend("glossary", backend)}
              onSelectCodexModel={(model) => selectCodexModel("glossary", model)}
              onSelectModel={(index) => selectModel("glossary", index)}
              onReasoningChange={(effort) => selectReasoning("glossary", effort)}
              onServiceTierChange={(tier) => selectServiceTier("glossary", tier)}
            />
            <WorkloadModelEditor
              kind="translation"
              title="Translation model"
              backend={config.translation_backend}
              model={config.translation_model}
              provider={config.translation_provider}
              choices={modelChoices(config)}
              codexModel={config.codex_translation_model}
              codexModels={codexModels}
              codexSignedIn={Boolean(codexAuth?.signed_in)}
              reasoningEffort={config.translation_reasoning_effort}
              serviceTier={config.translation_service_tier}
              onBackendChange={(backend) => selectBackend("translation", backend)}
              onSelectCodexModel={(model) => selectCodexModel("translation", model)}
              onSelectModel={(index) => selectModel("translation", index)}
              onReasoningChange={(effort) => selectReasoning("translation", effort)}
              onServiceTierChange={(tier) => selectServiceTier("translation", tier)}
            />
          </div>
          <section className="grid gap-3 rounded-md border p-3">
            <div className="text-sm font-semibold">Add model</div>
            <div className="grid gap-3 md:grid-cols-[1fr_auto_auto] md:items-end">
              <div className="grid gap-1.5">
                <Label htmlFor="new-model-settings">Model ID</Label>
                <Input
                  id="new-model-settings"
                  value={newModel}
                  placeholder="provider/model-name"
                  autoComplete="off"
                  onChange={(event) => {
                    setNewModel(event.target.value);
                    setNewProvider("");
                    setNewProviders([]);
                  }}
                />
              </div>
              <Button type="button" variant="outline" onClick={loadProviders} disabled={loadingProviders || !newModel.trim()}>
                {loadingProviders ? <Loader2 className="animate-spin" /> : <Settings />}
                Load providers
              </Button>
              <Button type="button" variant="outline" onClick={addCurrentModel} disabled={!newModel.trim() || !newProvider.trim()}>
                <Plus />
                Add model
              </Button>
            </div>
            {newProviders.length > 0 ? (
              <div className="grid gap-1.5">
                <Label htmlFor="new-model-provider-settings">Provider</Label>
                <Select value={newProvider} onValueChange={setNewProvider}>
                  <SelectTrigger id="new-model-provider-settings" className="w-full bg-background">
                    <SelectValue placeholder="Select provider" />
                  </SelectTrigger>
                  <SelectContent>
                    {newProviders.map((item) => (
                      <SelectItem key={item.provider} value={item.provider}>
                        {item.provider}
                        {item.service_tiers.length > 0
                          ? ` · ${item.service_tiers.map((tier) => SERVICE_TIER_NAMES[tier]).join(", ")}`
                          : ""}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : null}
          </section>
          {providerError ? <p className="text-xs text-destructive">{providerError}</p> : null}
          <section className="grid gap-1.5 rounded-md border p-3">
            <Label htmlFor="glossary-strategy-settings">Glossary context strategy</Label>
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
              Recent mode freezes terms seen in the previous 100 chapters, applies banked updates
              and rebuilds every 50 translated chapters, and appends exact returning terms.
            </p>
          </section>
          <section className="grid gap-1.5 rounded-md border p-3">
            <Label htmlFor="translation-concurrency-settings">Concurrent requests</Label>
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
                ? "Bulk translation runs glossary steps in chapter order and starts each chapter's translation as soon as its glossary step is done, however many are already running. Pairs well with a Flex translation tier. Provider rate limits still apply."
                : "Bulk translation runs glossary steps in chapter order and translates up to this many chapters at once."}
            </p>
          </section>
          {config.added_models.length > 0 ? (
            <div className="grid gap-2">
              <Label>Added models</Label>
              <div className="grid gap-1.5">
                {config.added_models.map((model, index) => (
                  <div key={`${model.provider}:${model.model}`} className="flex min-w-0 items-center gap-2 rounded-md border p-2 text-xs">
                    <span className="min-w-0 flex-1 truncate font-medium">{modelLabel(model)}</span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => removeAddedModel(index)}
                      aria-label={`Remove ${modelLabel(model)}`}
                      title="Remove model"
                    >
                      <Trash2 />
                    </Button>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </section>

        {codexAuth?.signed_in ? (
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

function WorkloadModelEditor({
  kind,
  title,
  backend,
  model,
  provider,
  choices,
  codexModel,
  codexModels,
  codexSignedIn,
  reasoningEffort,
  serviceTier,
  onBackendChange,
  onSelectModel,
  onSelectCodexModel,
  onReasoningChange,
  onServiceTierChange,
}: {
  kind: "glossary" | "translation";
  title: string;
  backend: LlmBackend;
  model: string;
  provider: string;
  choices: AddedModel[];
  codexModel: string;
  codexModels: CodexModels | null;
  codexSignedIn: boolean;
  reasoningEffort: ReasoningEffort;
  onBackendChange: (backend: LlmBackend) => void;
  onSelectModel: (index: string) => void;
  onSelectCodexModel: (model: string) => void;
  onReasoningChange: (effort: ReasoningEffort) => void;
  serviceTier: ServiceTier;
  onServiceTierChange: (tier: ServiceTier) => void;
}) {
  const available = codexModels?.models.some((item) => item.id === codexModel) ?? false;
  return (
    <div className="grid gap-3 rounded-md border p-3">
      <div className="grid gap-1.5">
        <Label htmlFor={`${kind}-backend-settings`}>Backend</Label>
        <Select value={backend} onValueChange={(value) => onBackendChange(value as LlmBackend)}>
          <SelectTrigger id={`${kind}-backend-settings`} className="w-full bg-background"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="openrouter">OpenRouter</SelectItem>
            <SelectItem value="codex" disabled={!codexSignedIn || !codexModels?.models.length}>ChatGPT / Codex</SelectItem>
          </SelectContent>
        </Select>
      </div>
      {backend === "openrouter" ? (
        <ModelProviderEditor kind={kind} title={title} model={model} provider={provider} choices={choices} onSelectModel={onSelectModel} plain />
      ) : (
        <div className="grid gap-1.5">
          <Label htmlFor={`${kind}-codex-model-settings`}>{title}</Label>
          <Select value={available ? codexModel : "unavailable"} onValueChange={onSelectCodexModel}>
            <SelectTrigger id={`${kind}-codex-model-settings`} className="w-full bg-background"><SelectValue /></SelectTrigger>
            <SelectContent>
              {!available ? <SelectItem value="unavailable" disabled>{codexModel || "Select a Codex model"} (unavailable)</SelectItem> : null}
              {codexModels?.models.map((item) => <SelectItem key={item.id} value={item.id}>{item.name}</SelectItem>)}
            </SelectContent>
          </Select>
          {!available ? <p className="text-xs text-destructive">Refresh models and select an available model.</p> : null}
        </div>
      )}
      <div className="grid gap-1.5">
        <Label htmlFor={`${kind}-reasoning-settings`}>Reasoning</Label>
        <Select value={reasoningEffort} onValueChange={(value) => onReasoningChange(value as ReasoningEffort)}>
          <SelectTrigger id={`${kind}-reasoning-settings`} className="w-full bg-background"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="none">None</SelectItem>
            <SelectItem value="low">Low</SelectItem>
            <SelectItem value="medium">Medium</SelectItem>
            <SelectItem value="high">High</SelectItem>
          </SelectContent>
        </Select>
        <p className="text-xs text-muted-foreground">Higher effort can improve difficult passages with additional latency and tokens.</p>
      </div>
      {backend === "openrouter" && model ? (
        <ServiceTierSelect kind={kind} model={model} provider={provider} serviceTier={serviceTier} onChange={onServiceTierChange} />
      ) : null}
    </div>
  );
}

const SERVICE_TIER_NAMES: Record<OptInServiceTier, string> = { flex: "Flex", priority: "Fast" };
const SERVICE_TIER_LABELS: Record<ServiceTier, string> = {
  default: "Default",
  flex: "Flex (cheaper, slower)",
  priority: "Fast (priority, pricier)",
};

type TierAvailability =
  | { status: "loading" }
  | { status: "ready"; tiers: OptInServiceTier[] }
  | { status: "error"; error: string };

// One endpoints request per model while the page is open, shared by both editors.
const providerRequests = new Map<string, Promise<OpenRouterProvider[]>>();

function modelProviders(model: string) {
  let request = providerRequests.get(model);
  if (!request) {
    request = api.openrouterProviders(model);
    providerRequests.set(model, request);
    request.catch(() => providerRequests.delete(model));
  }
  return request;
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

function ServiceTierSelect({
  kind,
  model,
  provider,
  serviceTier,
  onChange,
}: {
  kind: "glossary" | "translation";
  model: string;
  provider: string;
  serviceTier: ServiceTier;
  onChange: (tier: ServiceTier) => void;
}) {
  const availability = useAvailableTiers(model, provider);
  const available = availability.status === "ready" ? availability.tiers : [];
  // A saved tier stays listed until changed, even when this provider does not offer it.
  const offered = serviceTier === "default" || available.includes(serviceTier);
  const options: ServiceTier[] = ["default", ...available];
  if (!offered) options.push(serviceTier);
  const id = `${kind}-service-tier-settings`;

  let hint: { text: string; error?: boolean } | null = null;
  if (availability.status === "loading") hint = { text: "Checking which tiers this provider offers..." };
  else if (availability.status === "error") hint = { text: `Could not check available tiers: ${availability.error}`, error: true };
  else if (!offered) hint = { text: `${provider} does not offer ${SERVICE_TIER_NAMES[serviceTier as OptInServiceTier]} for this model, so requests run at standard rates.`, error: true };
  else if (available.includes("flex")) hint = { text: "Flex may wait longer when capacity is short; the app waits up to 30 minutes for it." };

  if (availability.status === "ready" && available.length === 0 && offered) {
    return (
      <div className="grid gap-1.5">
        <Label>Service tier</Label>
        <p className="text-xs text-muted-foreground">{provider} offers no Flex or Fast tier for this model.</p>
      </div>
    );
  }
  return (
    <div className="grid gap-1.5">
      <Label htmlFor={id}>Service tier</Label>
      <Select value={serviceTier} onValueChange={(value) => onChange(value as ServiceTier)}>
        <SelectTrigger id={id} className="w-full bg-background"><SelectValue /></SelectTrigger>
        <SelectContent>
          {options.map((tier) => (
            <SelectItem key={tier} value={tier}>
              {SERVICE_TIER_LABELS[tier]}{tier !== "default" && !available.includes(tier as OptInServiceTier) ? " (not offered)" : ""}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {hint ? <p className={`text-xs ${hint.error ? "text-destructive" : "text-muted-foreground"}`}>{hint.text}</p> : null}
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

function ModelProviderEditor({
  kind,
  title,
  model,
  provider,
  choices,
  onSelectModel,
  plain = false,
}: {
  kind: "glossary" | "translation";
  title: string;
  model: string;
  provider: string;
  choices: AddedModel[];
  onSelectModel: (index: string) => void;
  plain?: boolean;
}) {
  const selectedChoiceIndex = choices.findIndex(
    (item) => item.model === model && item.provider === provider
  );
  const selectedChoiceValue =
    selectedChoiceIndex >= 0 ? String(selectedChoiceIndex) : model ? "custom" : "";

  return (
    <div className={plain ? "grid gap-3" : "grid gap-3 rounded-md border p-3"}>
      {choices.length > 0 ? (
        <div className="grid gap-1.5">
          <Label htmlFor={`${kind}-saved-model-settings`}>{title}</Label>
          <Select value={selectedChoiceValue} onValueChange={onSelectModel}>
            <SelectTrigger id={`${kind}-saved-model-settings`} className="w-full bg-background">
              <SelectValue placeholder="Select model" />
            </SelectTrigger>
            <SelectContent>
              {selectedChoiceIndex < 0 && model ? (
                <SelectItem value="custom">{modelLabel({ model, provider })}</SelectItem>
              ) : null}
              {choices.map((item, index) => (
                <SelectItem key={`${item.provider}:${item.model}`} value={String(index)}>
                  {modelLabel(item)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : (
        <div className="text-sm font-semibold">{title}</div>
      )}
      {provider.trim() ? (
        <div className="text-xs text-muted-foreground">
          Provider: <span className="font-medium text-foreground">{provider}</span>
        </div>
      ) : null}
    </div>
  );
}

function mergeModels(models: AddedModel[], model: AddedModel) {
  if (models.some((item) => item.model === model.model && item.provider === model.provider)) {
    return models;
  }
  return [...models, model];
}

function modelLabel(model: AddedModel) {
  return `${model.model} (${model.provider})`;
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
