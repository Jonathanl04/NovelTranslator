import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/api";
import { useOnServerChange } from "@/state/revision";
import type { Config, Usage } from "@/types";
import { emptyUsageBucket } from "@/pages/shared";

const emptyConfig: Config = {
  has_openrouter_api_key: false,
  openrouter_api_key_mask: "",
  translation_backend: "openrouter",
  glossary_backend: "openrouter",
  translation_reasoning_effort: "none",
  glossary_reasoning_effort: "none",
  translation_service_tier: "default",
  glossary_service_tier: "default",
  codex_fast_mode: false,
  codex_wait_for_limit_reset: true,
  codex_translation_model: "",
  codex_glossary_model: "",
  translation_model: "",
  translation_provider: "",
  glossary_model: "",
  glossary_provider: "",
  glossary_strategy: "full",
  translation_concurrency: 4,
  added_models: [],
};

const emptyUsage: Usage = { total: emptyUsageBucket, by_model: {}, codex_api_estimates: {} };

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function useSettings(onStatus: (message: string, isError?: boolean) => void) {
  const [config, setConfig] = useState<Config>(emptyConfig);
  const [openrouterApiKey, setOpenrouterApiKey] = useState("");
  const [usage, setUsage] = useState<Usage>(emptyUsage);
  const requestVersion = useRef(0);
  const configRef = useRef(config);
  // The config as the server last sent it, to tell local edits from stale data.
  const serverConfigJson = useRef(JSON.stringify(config));
  const saveQueue = useRef<Promise<void>>(Promise.resolve());
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [loadVersion, setLoadVersion] = useState(0);

  useEffect(() => {
    let active = true;
    Promise.all([api.config(), api.usage()])
      .then(([nextConfig, nextUsage]) => {
        if (!active) return;
        if (requestVersion.current === 0) {
          configRef.current = nextConfig;
          serverConfigJson.current = JSON.stringify(nextConfig);
          setConfig(nextConfig);
        }
        setUsage(nextUsage);
      })
      .catch((error) => onStatus(errorMessage(error), true));
    return () => { active = false; };
  }, [loadVersion, onStatus]);

  // Token usage grows while translations run; keep the totals current.
  // Settings changed in another tab apply here too, unless edits are pending.
  useOnServerChange(() => {
    api.usage().then(setUsage).catch(() => undefined);
    if (saving) return;
    api.config().then((nextConfig) => {
      if (saving || JSON.stringify(configRef.current) !== serverConfigJson.current) return;
      configRef.current = nextConfig;
      serverConfigJson.current = JSON.stringify(nextConfig);
      setConfig(nextConfig);
    }).catch(() => undefined);
  });

  const save = useCallback(async (patch: Partial<Config> = {}) => {
    const version = ++requestVersion.current;
    const nextConfig = { ...configRef.current, ...patch };
    configRef.current = nextConfig;
    const saveApiKey = Object.keys(patch).length === 0;
    setSaving(true);
    setSaveError("");
    // Serialize writes, not just their responses: each snapshot includes preceding edits.
    const operation = saveQueue.current.then(async () => {
      try {
        const current = await api.config();
        const saved = await api.saveConfig({
          openrouter_api_key: saveApiKey && openrouterApiKey.trim() ? openrouterApiKey.trim() : undefined,
          keep_existing_openrouter_key: !saveApiKey || (!openrouterApiKey.trim() && current.has_openrouter_api_key),
          translation_backend: nextConfig.translation_backend,
          glossary_backend: nextConfig.glossary_backend,
          translation_reasoning_effort: nextConfig.translation_reasoning_effort,
          glossary_reasoning_effort: nextConfig.glossary_reasoning_effort,
          translation_service_tier: nextConfig.translation_service_tier,
          glossary_service_tier: nextConfig.glossary_service_tier,
          codex_fast_mode: nextConfig.codex_fast_mode,
          codex_wait_for_limit_reset: nextConfig.codex_wait_for_limit_reset,
          codex_translation_model: nextConfig.codex_translation_model,
          codex_glossary_model: nextConfig.codex_glossary_model,
          translation_model: nextConfig.translation_model,
          translation_provider: nextConfig.translation_provider,
          glossary_model: nextConfig.glossary_model,
          glossary_provider: nextConfig.glossary_provider,
          glossary_strategy: nextConfig.glossary_strategy,
          translation_concurrency: nextConfig.translation_concurrency,
          added_models: nextConfig.added_models,
        });
        if (version !== requestVersion.current) return;
        configRef.current = saved;
        serverConfigJson.current = JSON.stringify(saved);
        setConfig(saved);
        if (saveApiKey) setOpenrouterApiKey((currentKey) => currentKey === openrouterApiKey ? "" : currentKey);
        onStatus("Settings saved.");
      } catch (error) {
        if (version === requestVersion.current) {
          setSaveError(errorMessage(error));
          onStatus(errorMessage(error), true);
        }
      } finally {
        if (version === requestVersion.current) setSaving(false);
      }
    });
    saveQueue.current = operation;
    await operation;
  }, [onStatus, openrouterApiKey]);

  const resetUsage = useCallback(async () => {
    try { setUsage(await api.resetUsage()); onStatus("Token usage reset."); }
    catch (error) { onStatus(errorMessage(error), true); }
  }, [onStatus]);

  const updateConfig = useCallback((patch: Partial<Config>) => {
    configRef.current = { ...configRef.current, ...patch };
    setConfig(configRef.current);
  }, []);

  const reload = useCallback(() => setLoadVersion((version) => version + 1), []);
  return { config, openrouterApiKey, resetUsage, save, saving, saveError, reload, setOpenrouterApiKey, setUsage, updateConfig, usage };
}
