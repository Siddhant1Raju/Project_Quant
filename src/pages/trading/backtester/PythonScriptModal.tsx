import { useState } from "react";
import { Check, ShieldAlert, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { backtestApi, type VettedScript } from "../../../services/api/backtestClient.ts";
import { toast } from "../../../services/toast.ts";

const STARTER_STRATEGY = `import polars as pl


def generate_signals(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    fast = int(params.get("fast", 10))
    slow = int(params.get("slow", 20))
    f_sma = pl.col("close").rolling_mean(fast)
    s_sma = pl.col("close").rolling_mean(slow)
    prev_f = f_sma.shift(1)
    prev_s = s_sma.shift(1)
    sig = (
        pl.when((f_sma > s_sma) & (prev_f <= prev_s))
        .then(1)
        .when((f_sma < s_sma) & (prev_f >= prev_s))
        .then(-1)
        .otherwise(0)
        .alias("signal")
    )
    return df.with_columns(sig)
`;

interface PythonScriptModalProps {
  isOpen: boolean;
  scripts: VettedScript[];
  selectedScriptId: string;
  onClose: () => void;
  onSaved: (script: VettedScript) => void;
  onDeleted: (scriptId: string) => void;
}

export function PythonScriptModal({
  isOpen,
  scripts,
  selectedScriptId,
  onClose,
  onSaved,
  onDeleted,
}: PythonScriptModalProps) {
  const existing = scripts.find((s) => s.id === selectedScriptId);
  const initialBuiltin = Boolean(existing?.is_builtin);
  const [editingId, setEditingId] = useState<string | null>(
    existing && !existing.is_builtin ? existing.id : null,
  );
  const [name, setName] = useState(
    existing ? (existing.is_builtin ? `${existing.name} (Read-Only)` : existing.name) : "Custom Crossover",
  );
  const [description, setDescription] = useState(
    existing ? existing.description : "Vectorized Polars Spot strategy",
  );
  const [source, setSource] = useState(
    existing ? existing.source_code || STARTER_STRATEGY : STARTER_STRATEGY,
  );
  const [viewedBuiltinId, setViewedBuiltinId] = useState<string | null>(
    initialBuiltin && existing ? existing.id : null,
  );
  const viewingBuiltin = viewedBuiltinId !== null;
  const [astErrors, setAstErrors] = useState<string[]>([]);
  const [astOk, setAstOk] = useState(false);
  const [astBuiltin, setAstBuiltin] = useState(false);
  const [saving, setSaving] = useState(false);

  if (!isOpen) return null;

  const loadScript = (s: VettedScript) => {
    setEditingId(s.is_builtin ? null : s.id);
    setViewedBuiltinId(s.is_builtin ? s.id : null);
    setName(s.is_builtin ? `${s.name} (Read-Only)` : s.name);
    setDescription(s.description);
    setSource(s.source_code || STARTER_STRATEGY);
    setAstErrors([]);
    setAstOk(false);
    setAstBuiltin(false);
  };

  const handleValidate = async () => {
    try {
      const targetId = viewedBuiltinId ?? editingId ?? undefined;
      const res = await backtestApi.validateScript(source, targetId);
      setAstErrors(res.errors);
      setAstOk(res.valid);
      setAstBuiltin(Boolean(res.builtin));
    } catch (err) {
      toast.error("Validation Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const saved = editingId
        ? await backtestApi.updateScript(editingId, { name, description, source_code: source })
        : await backtestApi.createScript({ name, description, source_code: source });
      toast.success("Strategy Saved", saved.name);
      onSaved(saved);
      onClose();
    } catch (err) {
      toast.error("Save Rejected", err instanceof Error ? err.message : "AST violation");
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!editingId) return;
    try {
      await backtestApi.deleteScript(editingId);
      onDeleted(editingId);
      onClose();
    } catch (err) {
      toast.error("Delete Failed", err instanceof Error ? err.message : "Error");
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent
        hideClose
        data-testid="python-script-modal"
        className="max-w-3xl"
      >
        <div className="flex items-center justify-between">
          <DialogHeader>
            <DialogTitle>Python Strategy Editor (Sandboxed AST)</DialogTitle>
            <DialogDescription className="text-xs">
              Allowlisted modules only (polars, numpy, math, decimal, quant_sdk). No network, file IO, or lookahead.
            </DialogDescription>
          </DialogHeader>
          <Button size="icon" variant="ghost" onClick={onClose} aria-label="Close Python Editor">
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {scripts.map((s) => (
            <Button
              key={s.id}
              size="sm"
              variant={editingId === s.id || viewedBuiltinId === s.id ? "default" : "outline"}
              onClick={() => loadScript(s)}
              className="h-6 px-2 text-xs"
            >
              {s.name}
            </Button>
          ))}
          <Button
            size="sm"
            variant={editingId === null && !viewingBuiltin ? "secondary" : "outline"}
            onClick={() => {
              setEditingId(null);
              setViewedBuiltinId(null);
              setName("Custom Strategy");
              setDescription("User Spot strategy");
              setSource(STARTER_STRATEGY);
              setAstErrors([]);
              setAstOk(false);
              setAstBuiltin(false);
            }}
            className="h-6 px-2 text-xs"
          >
            + New Template
          </Button>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          <Input
            value={name}
            readOnly={viewingBuiltin}
            onChange={(e) => setName(e.target.value)}
            placeholder="Strategy Name"
          />
          <Input
            value={description}
            readOnly={viewingBuiltin}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Short description"
          />
        </div>

        <textarea
          value={source}
          readOnly={viewingBuiltin}
          onChange={(e) => {
            setSource(e.target.value);
            setAstOk(false);
            setAstBuiltin(false);
          }}
          rows={12}
          spellCheck={false}
          className="w-full p-2.5 rounded-sm bg-secondary border border-border text-foreground font-mono text-xs resize-y"
        />

        {viewingBuiltin && (
          <div className="text-xs text-muted-foreground">
            Built-in vetted NautilusTrader strategy (read-only). Click &ldquo;+ New Template&rdquo;
            to create a custom vectorized strategy.
          </div>
        )}

        {astErrors.length > 0 && (
          <div className="p-2 rounded-sm bg-destructive/15 border border-destructive/40 text-xs text-destructive space-y-0.5">
            {astErrors.map((err, i) => (
              <div key={i} className="flex items-center gap-1.5">
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span>{err}</span>
              </div>
            ))}
          </div>
        )}

        {astOk && astErrors.length === 0 && (
          <div className="text-xs text-buy flex items-center gap-1">
            <Check className="h-3.5 w-3.5" />{" "}
            {astBuiltin
              ? "Built-in vetted script hash verified."
              : "AST allowlist & generate_signals check passed."}
          </div>
        )}

        <div className="flex items-center justify-between pt-1">
          {editingId ? (
            <Button size="sm" variant="destructive" onClick={handleDelete} className="gap-1">
              <Trash2 className="h-3.5 w-3.5" /> Delete Script
            </Button>
          ) : (
            <span />
          )}
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" onClick={handleValidate}>
              Validate AST
            </Button>
            <Button
              size="sm"
              variant="default"
              loading={saving}
              disabled={viewingBuiltin}
              onClick={handleSave}
            >
              {editingId ? "Update Strategy" : "Save Strategy"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
