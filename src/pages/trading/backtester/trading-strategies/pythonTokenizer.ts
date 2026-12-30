export type PyTokenKind =
  | "plain"
  | "keyword"
  | "string"
  | "comment"
  | "number"
  | "fn"
  | "decorator"
  | "self";

export interface PyToken {
  kind: PyTokenKind;
  text: string;
}

const KEYWORDS = new Set([
  "and", "as", "assert", "async", "await", "break", "class", "continue",
  "def", "del", "elif", "else", "except", "False", "finally", "for",
  "from", "global", "if", "import", "in", "is", "lambda", "None",
  "nonlocal", "not", "or", "pass", "raise", "return", "True", "try",
  "while", "with", "yield",
]);

const TOKEN_RE =
  /("""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|#[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|@[A-Za-z_][A-Za-z0-9_.]*|\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;

/** Lightweight, safe (no HTML injection) Python tokenizer for VS Code-style highlighting. */
export function tokenizePython(source: string): PyToken[] {
  const tokens: PyToken[] = [];
  let lastIndex = 0;
  let prevWord = "";

  TOKEN_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = TOKEN_RE.exec(source)) !== null) {
    const start = match.index;
    const text = match[0];
    if (start > lastIndex) {
      tokens.push({ kind: "plain", text: source.slice(lastIndex, start) });
    }
    const afterChar = source[start + text.length] ?? "";

    let kind: PyTokenKind = "plain";
    if (text.startsWith("#")) {
      kind = "comment";
    } else if (
      text.startsWith('"""') ||
      text.startsWith("'''") ||
      text.startsWith('"') ||
      text.startsWith("'")
    ) {
      kind = "string";
    } else if (text.startsWith("@")) {
      kind = "decorator";
    } else if (/^\d/.test(text)) {
      kind = "number";
    } else if (KEYWORDS.has(text)) {
      kind = "keyword";
      prevWord = text;
    } else if (text === "self" || text === "cls") {
      kind = "self";
      prevWord = "";
    } else if (prevWord === "def" || prevWord === "class" || afterChar === "(") {
      kind = "fn";
      prevWord = "";
    } else {
      prevWord = "";
    }

    if (kind !== "keyword" && text.trim() !== "") prevWord = "";
    tokens.push({ kind, text });
    lastIndex = start + text.length;
  }

  if (lastIndex < source.length) {
    tokens.push({ kind: "plain", text: source.slice(lastIndex) });
  }
  return tokens;
}

export const PY_TOKEN_CLASS: Record<PyTokenKind, string> = {
  plain: "text-foreground",
  keyword: "text-primary font-medium",
  string: "text-success",
  comment: "text-muted-foreground italic",
  number: "text-destructive",
  fn: "text-warning",
  decorator: "text-warning italic",
  self: "text-muted-foreground italic",
};
