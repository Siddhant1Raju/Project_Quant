import { useState } from "react";
import { Calendar as CalendarIcon, ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";

const WEEKDAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"] as const;
const MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;
const MONTHS_LONG = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
] as const;

type PickerView = "days" | "months" | "years";

const formatIso = (y: number, m: number, d: number) =>
  `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

function parseIso(iso: string): { year: number; month: number; day: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso.trim());
  if (!m) return null;
  const [year, month, day] = [Number(m[1]), Number(m[2]) - 1, Number(m[3])];
  const d = new Date(Date.UTC(year, month, day));
  if (d.getUTCFullYear() !== year || d.getUTCMonth() !== month || d.getUTCDate() !== day) return null;
  return { year, month, day };
}

function todayIsoUtc(): string {
  const now = new Date();
  return formatIso(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
}

function buildCalendarDays(year: number, month: number) {
  const firstDow = new Date(Date.UTC(year, month, 1)).getUTCDay();
  const daysInMonth = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const prevMonthDays = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const cells: Array<{ iso: string; day: number; inMonth: boolean }> = [];
  for (let i = firstDow - 1; i >= 0; i--) {
    const day = prevMonthDays - i;
    const d = new Date(Date.UTC(year, month - 1, day));
    cells.push({ iso: formatIso(d.getUTCFullYear(), d.getUTCMonth(), day), day, inMonth: false });
  }
  for (let day = 1; day <= daysInMonth; day++) cells.push({ iso: formatIso(year, month, day), day, inMonth: true });
  const trailing = cells.length % 7 === 0 ? 0 : 7 - (cells.length % 7);
  for (let day = 1; day <= trailing; day++) {
    const d = new Date(Date.UTC(year, month + 1, day));
    cells.push({ iso: formatIso(d.getUTCFullYear(), d.getUTCMonth(), day), day, inMonth: false });
  }
  return cells;
}

export interface DatePickerProps {
  /** Controlled ISO date string ("YYYY-MM-DD") in UTC. */
  value: string;
  onChange: (value: string) => void;
  id?: string;
  min?: string;
  max?: string;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
  "data-testid"?: string;
}

/** Theme-aware UTC calendar popover date picker (zero extra dependencies). */
export function DatePicker({
  value,
  onChange,
  id,
  min,
  max,
  placeholder = "YYYY-MM-DD",
  disabled = false,
  className,
  "aria-label": ariaLabel,
  "data-testid": testId,
}: DatePickerProps) {
  const todayIso = todayIsoUtc();
  const parsed = parseIso(value);
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<PickerView>("days");
  const [cursorYear, setCursorYear] = useState(() => parsed?.year ?? new Date().getUTCFullYear());
  const [cursorMonth, setCursorMonth] = useState(() => parsed?.month ?? new Date().getUTCMonth());

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (next) {
      const target = parseIso(value) ?? parseIso(todayIso)!;
      setCursorYear(target.year);
      setCursorMonth(target.month);
      setView("days");
    }
  };

  const shiftMonth = (delta: number) => {
    const d = new Date(Date.UTC(cursorYear, cursorMonth + delta, 1));
    setCursorYear(d.getUTCFullYear());
    setCursorMonth(d.getUTCMonth());
  };

  const isDisabledDay = (iso: string) =>
    Boolean((min && iso < min) || (max && iso > max));

  const selectDate = (iso: string) => {
    if (isDisabledDay(iso)) return;
    onChange(iso);
    setOpen(false);
  };

  const yearStart = Math.floor(cursorYear / 12) * 12;
  const days = view === "days" ? buildCalendarDays(cursorYear, cursorMonth) : [];

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger asChild>
        <Button
          id={id}
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          aria-label={ariaLabel}
          data-testid={testId}
          className={cn(
            "h-7 min-w-[7.75rem] justify-between gap-2 bg-input px-2 font-mono text-xs font-normal tabular-nums text-foreground hover:border-primary/60 hover:bg-accent-soft",
            !parsed && "text-muted-foreground",
            className,
          )}
        >
          <span>{parsed ? value : placeholder}</span>
          <CalendarIcon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        </Button>
      </PopoverTrigger>

      <PopoverContent align="start" className="w-60 p-2">
        <div className="mb-1.5 flex items-center justify-between gap-1">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={view === "years" ? "Previous years" : "Previous month"}
            className="h-6 w-6 hover:bg-primary/25 hover:text-foreground"
            onClick={() => {
              if (view === "years") setCursorYear((y) => y - 12);
              else if (view === "months") setCursorYear((y) => y - 1);
              else shiftMonth(-1);
            }}
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </Button>

          <div className="flex items-center gap-0.5">
            {view === "days" && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-6 px-1.5 text-xs font-medium hover:bg-primary/25 hover:text-foreground"
                onClick={() => setView("months")}
              >
                {MONTHS_LONG[cursorMonth]}
              </Button>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-6 px-1.5 font-mono text-xs font-medium tabular-nums hover:bg-primary/25 hover:text-foreground"
              onClick={() => setView((v) => (v === "years" ? "days" : "years"))}
            >
              {view === "years" ? `${yearStart}–${yearStart + 11}` : cursorYear}
            </Button>
          </div>

          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={view === "years" ? "Next years" : "Next month"}
            className="h-6 w-6 hover:bg-primary/25 hover:text-foreground"
            onClick={() => {
              if (view === "years") setCursorYear((y) => y + 12);
              else if (view === "months") setCursorYear((y) => y + 1);
              else shiftMonth(1);
            }}
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </Button>
        </div>

        {view === "months" && (
          <div className="grid grid-cols-3 gap-1 py-1">
            {MONTHS_SHORT.map((label, idx) => (
              <Button
                key={label}
                type="button"
                size="sm"
                variant={idx === cursorMonth ? "default" : "ghost"}
                className={cn("h-7 text-xs", idx !== cursorMonth && "hover:bg-primary/25 hover:text-foreground")}
                onClick={() => {
                  setCursorMonth(idx);
                  setView("days");
                }}
              >
                {label}
              </Button>
            ))}
          </div>
        )}

        {view === "years" && (
          <div className="grid grid-cols-3 gap-1 py-1">
            {Array.from({ length: 12 }, (_, i) => yearStart + i).map((yr) => (
              <Button
                key={yr}
                type="button"
                size="sm"
                variant={yr === cursorYear ? "default" : "ghost"}
                className={cn("h-7 font-mono text-xs tabular-nums", yr !== cursorYear && "hover:bg-primary/25 hover:text-foreground")}
                onClick={() => {
                  setCursorYear(yr);
                  setView("months");
                }}
              >
                {yr}
              </Button>
            ))}
          </div>
        )}

        {view === "days" && (
          <>
            <div className="mb-1 grid grid-cols-7 text-center font-mono text-2xs text-muted-foreground">
              {WEEKDAYS.map((wd) => (
                <span key={wd} className="py-0.5">
                  {wd}
                </span>
              ))}
            </div>
            <div className="grid grid-cols-7 gap-0.5">
              {days.map((cell) => {
                const isSelected = cell.iso === value;
                const isToday = cell.iso === todayIso;
                const blocked = isDisabledDay(cell.iso);
                return (
                  <button
                    key={cell.iso}
                    type="button"
                    disabled={blocked}
                    data-date={cell.iso}
                    aria-label={cell.iso}
                    aria-pressed={isSelected}
                    onClick={() => selectDate(cell.iso)}
                    className={cn(
                      "flex h-7 w-full items-center justify-center rounded-sm font-mono text-xs tabular-nums transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-30",
                      isSelected
                        ? "bg-primary font-medium text-primary-foreground"
                        : cell.inMonth
                          ? "text-foreground hover:bg-primary/25 hover:ring-1 hover:ring-inset hover:ring-primary/60"
                          : "text-muted-foreground/40 hover:bg-primary/20 hover:text-foreground hover:ring-1 hover:ring-inset hover:ring-primary/40",
                      isToday && !isSelected && "ring-1 ring-inset ring-border",
                    )}
                  >
                    {cell.day}
                  </button>
                );
              })}
            </div>
          </>
        )}

        <div className="mt-1.5 flex items-center justify-between border-t border-border pt-1.5">
          <span className="font-mono text-2xs text-muted-foreground">UTC</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={isDisabledDay(todayIso)}
            className="h-6 px-2 text-2xs hover:bg-primary/25 hover:text-foreground"
            onClick={() => selectDate(todayIso)}
          >
            Today
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
