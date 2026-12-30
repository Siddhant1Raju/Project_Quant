import type { KeyboardEvent } from "react";
import { Check, Plus, ShieldAlert, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { VettedScript } from "../../../../services/api/backtestClient.ts";
import { PythonCodeEditor } from "./PythonCodeEditor.tsx";

const NEW_TEMPLATE_VALUE = "__new_template__";

interface StrategyCodePaneProps {
  scripts: VettedScript[];
  selectedScriptId: string | null;
  viewingBuiltin: boolean;
  isDirty: boolean;
  mutationLocked: boolean;
  name: string;
  description: string;
  source: string;
  astErrors: string[];
  astOk: boolean;
  astBuiltin: boolean;
  saving: boolean;
  validating: boolean;
  onSelectScript: (scriptId: string) => void;
  onNewTemplate: () => void;
  onChangeName: (v: string) => void;
  onChangeDescription: (v: string) => void;
  onChangeSource: (v: string) => void;
  onValidate: () => void;
  onSave: () => void;
  onDelete: () => void;
  onRunShortcut: () => void;
}

/** Top-left code editor pane for Trading Strategies (read-only built-ins + custom vectorized CRUD). */
export function StrategyCodePane({
  scripts,
  selectedScriptId,
  viewingBuiltin,
  isDirty,
  mutationLocked,
  name,
  description,
  source,
  astErrors,
  astOk,
  astBuiltin,
  saving,
  validating,
  onSelectScript,
  onNewTemplate,
  onChangeName,
  onChangeDescription,
  onChangeSource,
  onValidate,
  onSave,
  onDelete,
  onRunShortcut,
}: StrategyCodePaneProps) {
  const selectValue = selectedScriptId ?? NEW_TEMPLATE_VALUE;

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      onRunShortcut();
      return;
    }
    if (viewingBuiltin || e.key !== "Tab") return;
    e.preventDefault();
    const ta = e.currentTarget;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const lineStart = start === 0 ? 0 : source.lastIndexOf("\n", start - 1) + 1;
    const isMultiLine = source.slice(start, end).includes("\n");
    if (e.shiftKey || isMultiLine) {
      const endForLine = end > start && source[end - 1] === "\n" ? end - 1 : end;
      const lineEndIdx = source.indexOf("\n", endForLine);
      const blockEnd = lineEndIdx === -1 ? source.length : lineEndIdx;
      const lines = source.slice(lineStart, blockEnd).split("\n");
      let firstDelta = 0;
      let totalDelta = 0;
      const updated = lines
        .map((line, i) => {
          if (e.shiftKey) {
            const m = /^( {1,4}|\t)/.exec(line);
            const rem = m ? m[0].length : 0;
            if (i === 0) firstDelta = -rem;
            totalDelta -= rem;
            return line.slice(rem);
          }
          if (i === 0) firstDelta = 4;
          totalDelta += 4;
          return `    ${line}`;
        })
        .join("\n");
      if (totalDelta === 0) return;
      onChangeSource(source.slice(0, lineStart) + updated + source.slice(blockEnd));
      requestAnimationFrame(() => {
        const nextStart = Math.max(lineStart, start + firstDelta);
        ta.setSelectionRange(nextStart, Math.max(nextStart, end + totalDelta));
      });
      return;
    }
    const next = source.slice(0, start) + "    " + source.slice(end);
    onChangeSource(next);
    requestAnimationFrame(() => {
      ta.setSelectionRange(start + 4, start + 4);
    });
  };

  return (
    <Card className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-card border-border">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border bg-panel-header px-2.5 py-1.5">
        <Select
          value={selectValue}
          onValueChange={(v) => {
            if (v === NEW_TEMPLATE_VALUE) onNewTemplate();
            else onSelectScript(v);
          }}
        >
          <SelectTrigger
            className="h-7 min-w-0 flex-1 bg-secondary text-xs"
            aria-label="Select strategy script"
            data-testid="strategy-script-select"
          >
            <SelectValue placeholder="Select strategy" />
          </SelectTrigger>
          <SelectContent>
            {scripts.map((s) => (
              <SelectItem key={s.id} value={s.id} className="text-xs">
                {s.name} {s.is_builtin ? "(built-in)" : "(custom)"}
              </SelectItem>
            ))}
            <SelectItem value={NEW_TEMPLATE_VALUE} className="text-xs text-muted-foreground">
              New Vectorized Template
            </SelectItem>
          </SelectContent>
        </Select>

        {viewingBuiltin ? (
          <Badge variant="outline" className="shrink-0">Read-Only</Badge>
        ) : isDirty ? (
          <Badge variant="warning" className="shrink-0">Unsaved</Badge>
        ) : null}

        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={onNewTemplate}
          className="h-7 gap-1 px-2 text-xs shrink-0"
        >
          <Plus className="h-3 w-3" />
          New Template
        </Button>
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-2 p-2.5 overflow-hidden">
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 shrink-0">
          <Input
            value={name}
            readOnly={viewingBuiltin}
            onChange={(e) => onChangeName(e.target.value)}
            placeholder="Strategy Name"
            aria-label="Strategy Name"
            className="h-7 text-xs"
          />
          <Input
            value={description}
            readOnly={viewingBuiltin}
            onChange={(e) => onChangeDescription(e.target.value)}
            placeholder="Short description"
            aria-label="Strategy Description"
            className="h-7 text-xs"
          />
        </div>

        <PythonCodeEditor
          value={source}
          readOnly={viewingBuiltin}
          onChange={onChangeSource}
          onKeyDown={handleKeyDown}
        />

        {astErrors.length > 0 && (
          <div className="shrink-0 space-y-0.5 rounded-sm border border-destructive/40 bg-destructive/15 p-2 text-xs text-destructive max-h-20 overflow-y-auto">
            {astErrors.map((err, i) => (
              <div key={i} className="flex items-start gap-1.5">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span className="break-words">{err}</span>
              </div>
            ))}
          </div>
        )}

        {astOk && astErrors.length === 0 && (
          <div className="flex shrink-0 items-center gap-1 text-xs text-buy">
            <Check className="h-3.5 w-3.5" />
            {astBuiltin
              ? "Built-in vetted script hash verified."
              : "AST allowlist & generate_signals check passed."}
          </div>
        )}

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-1.5 pt-0.5">
          <div>
            {selectedScriptId && !viewingBuiltin && (
              <Button
                type="button"
                size="sm"
                variant="destructive"
                disabled={mutationLocked || saving || validating}
                onClick={onDelete}
                className="h-7 gap-1 px-2 text-xs"
              >
                <Trash2 className="h-3 w-3" />
                Delete
              </Button>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <span className="hidden text-2xs text-muted-foreground sm:inline">
              Ctrl/Cmd+Enter to test
            </span>
            <Button
              type="button"
              size="sm"
              variant="outline"
              loading={validating}
              onClick={onValidate}
              className="h-7 px-2.5 text-xs"
            >
              Validate AST
            </Button>
            <Button
              type="button"
              size="sm"
              variant="default"
              loading={saving}
              disabled={viewingBuiltin || mutationLocked}
              onClick={onSave}
              className="h-7 px-2.5 text-xs"
            >
              {selectedScriptId && !viewingBuiltin ? "Update" : "Save"}
            </Button>
          </div>
        </div>
      </div>
    </Card>
  );
}
