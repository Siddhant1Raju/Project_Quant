import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { backtestApi, type VettedScript } from "../../../../services/api/backtestClient.ts";
import { toast } from "../../../../services/toast.ts";
import { STARTER_STRATEGY } from "./starterStrategy.ts";
import { defaultParamsJsonForScript } from "./strategyHelpers.ts";

interface UseScriptEditorParams {
  scripts: VettedScript[];
  onScriptSaved: (script: VettedScript) => void;
  onScriptDeleted: (scriptId: string) => void;
  onScriptLoaded?: (paramsJson: string) => void;
  onDeletedCleanup?: (scriptId: string) => void;
  isMutationLocked: (scriptId: string | null) => boolean;
}

/** Manages Python strategy script selection, dirty state, AST validation, and guarded CRUD. */
export function useScriptEditor({
  scripts,
  onScriptSaved,
  onScriptDeleted,
  onScriptLoaded,
  onDeletedCleanup,
  isMutationLocked,
}: UseScriptEditorParams) {
  const [selectedScriptId, setSelectedScriptId] = useState<string | null>("sma_crossover");
  const [name, setName] = useState("SMA Crossover");
  const [description, setDescription] = useState("");
  const [source, setSource] = useState(STARTER_STRATEGY);
  const [astErrors, setAstErrors] = useState<string[]>([]);
  const [astOk, setAstOk] = useState(false);
  const [astBuiltin, setAstBuiltin] = useState(false);
  const [validating, setValidating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const contextEpochRef = useRef(0);
  const saveReqIdRef = useRef(0);
  const validateReqIdRef = useRef(0);
  const initializedRef = useRef(false);

  const selectedScript = useMemo(
    () => (selectedScriptId ? scripts.find((s) => s.id === selectedScriptId) ?? null : null),
    [scripts, selectedScriptId],
  );
  const viewingBuiltin = Boolean(selectedScript?.is_builtin);
  const isDirty = useMemo(() => {
    if (viewingBuiltin) return false;
    if (!selectedScript) return true;
    return (
      name !== selectedScript.name ||
      description !== selectedScript.description ||
      source !== (selectedScript.source_code ?? "")
    );
  }, [viewingBuiltin, selectedScript, name, description, source]);

  const loadScriptIntoEditor = useCallback(
    (script: VettedScript) => {
      contextEpochRef.current += 1;
      setSelectedScriptId(script.id);
      setName(script.is_builtin ? `${script.name} (Read-Only)` : script.name);
      setDescription(script.description);
      setSource(script.source_code || STARTER_STRATEGY);
      setAstErrors([]);
      setAstOk(false);
      setAstBuiltin(false);
      setValidating(false);
      setSaving(false);
      onScriptLoaded?.(defaultParamsJsonForScript(script.id));
    },
    [onScriptLoaded],
  );

  useEffect(() => {
    if (initializedRef.current || scripts.length === 0) return;
    initializedRef.current = true;
    loadScriptIntoEditor(scripts.find((s) => s.id === "sma_crossover") ?? scripts[0]!);
  }, [scripts, loadScriptIntoEditor]);

  const handleNewTemplate = () => {
    contextEpochRef.current += 1;
    setSelectedScriptId(null);
    setName("Custom Strategy");
    setDescription("Vectorized Polars strategy");
    setSource(STARTER_STRATEGY);
    setAstErrors([]);
    setAstOk(false);
    setAstBuiltin(false);
    setValidating(false);
    setSaving(false);
    onScriptLoaded?.(defaultParamsJsonForScript("custom"));
  };

  const saveCurrentScript = async (): Promise<VettedScript | null> => {
    const epoch = contextEpochRef.current;
    const reqId = ++saveReqIdRef.current;
    setSaving(true);
    try {
      const saved =
        selectedScriptId && !viewingBuiltin
          ? await backtestApi.updateScript(selectedScriptId, { name, description, source_code: source })
          : await backtestApi.createScript({ name, description, source_code: source });
      onScriptSaved(saved);
      if (contextEpochRef.current !== epoch || saveReqIdRef.current !== reqId) return null;
      setSelectedScriptId(saved.id);
      setName(saved.name);
      setDescription(saved.description);
      setSource(saved.source_code ?? source);
      setAstErrors([]);
      setAstOk(true);
      setAstBuiltin(false);
      toast.success("Strategy Saved", saved.name);
      return saved;
    } catch (err) {
      if (contextEpochRef.current === epoch && saveReqIdRef.current === reqId) {
        const msg = err instanceof Error ? err.message : "AST validation rejected";
        setAstErrors([msg]);
        setAstOk(false);
        toast.error("Save Rejected", msg);
      }
      return null;
    } finally {
      if (saveReqIdRef.current === reqId) setSaving(false);
    }
  };

  const handleValidate = async () => {
    const epoch = contextEpochRef.current;
    const reqId = ++validateReqIdRef.current;
    setValidating(true);
    try {
      const res = await backtestApi.validateScript(source, selectedScriptId ?? undefined);
      if (contextEpochRef.current !== epoch || validateReqIdRef.current !== reqId) return;
      setAstErrors(res.errors);
      setAstOk(res.valid);
      setAstBuiltin(Boolean(res.builtin));
    } catch (err) {
      if (contextEpochRef.current === epoch && validateReqIdRef.current === reqId) {
        toast.error("Validation Failed", err instanceof Error ? err.message : "Error");
      }
    } finally {
      if (validateReqIdRef.current === reqId) setValidating(false);
    }
  };

  const handleDelete = async () => {
    if (!selectedScriptId || viewingBuiltin || deleting || saving || isMutationLocked(selectedScriptId)) {
      return;
    }
    const deletingId = selectedScriptId;
    setDeleting(true);
    try {
      await backtestApi.deleteScript(deletingId);
      contextEpochRef.current += 1;
      onScriptDeleted(deletingId);
      onDeletedCleanup?.(deletingId);
      const fallback = scripts.find((s) => s.id !== deletingId);
      if (fallback) loadScriptIntoEditor(fallback);
      else handleNewTemplate();
      toast.success("Strategy Deleted", name);
    } catch (err) {
      toast.error("Delete Failed", err instanceof Error ? err.message : "Error");
    } finally {
      setDeleting(false);
    }
  };

  return {
    selectedScriptId, viewingBuiltin, isDirty,
    name, setName, description, setDescription, source, setSource,
    astErrors, astOk, setAstOk, astBuiltin, setAstBuiltin, validating, saving, deleting,
    loadScriptIntoEditor, handleNewTemplate, saveCurrentScript, handleValidate, handleDelete,
  };
}
