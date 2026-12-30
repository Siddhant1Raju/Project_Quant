import type { IChartApi, IPriceLine, ISeriesApi } from "lightweight-charts";
import { Eye, EyeOff, Loader2, Maximize2, Minimize2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useChartPreferences } from "../../../../hooks/useChartPreferences.ts";
import type { BacktestTradeDto } from "../../../../services/api/backtestClient.ts";
import type { DataInventoryItemDto, PreviewCandleDto } from "../../../../services/api/dataClient.ts";
import { CHART_COLORS, mergeChartColors } from "../../constants.ts";
import { useIsDarkTheme } from "../../data-manager/DataPreviewDialog.tsx";
import { mountPreviewChart } from "../../data-manager/previewChartController.ts";
import {
  syncPreviewChartOptions,
  syncPreviewLastPriceLine,
  type PreviewViewportAnchor,
} from "../../data-manager/previewChartSetup.ts";
import { intervalToSeconds, snapTradesToBars } from "./strategyHelpers.ts";

interface StrategyPreviewChartProps {
  item: DataInventoryItemDto | null;
  interval: string;
  trades: readonly BacktestTradeDto[];
  showMarkers: boolean;
  isMaximized: boolean;
  jumpTarget: { beforeTs: number; token: number } | null;
  onToggleMarkers: () => void;
  onToggleMaximize: () => void;
}

/**
 * Full-width draggable/zoomable local-data candlestick preview for Trading Strategies.
 * Reuses mountPreviewChart (bidirectional paging + ResizeObserver) without duplicating it.
 */
export function StrategyPreviewChart({
  item,
  interval,
  trades,
  showMarkers,
  isMaximized,
  jumpTarget,
  onToggleMarkers,
  onToggleMaximize,
}: StrategyPreviewChartProps) {
  const chartPrefs = useChartPreferences();
  const isDark = useIsDarkTheme();
  const colors = useMemo(
    () => mergeChartColors(isDark ? CHART_COLORS.dark : CHART_COLORS.light, chartPrefs),
    [isDark, chartPrefs],
  );

  const [containerEl, setContainerEl] = useState<HTMLDivElement | null>(null);
  const [loadingInitial, setLoadingInitial] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadingNewer, setLoadingNewer] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadedCount, setLoadedCount] = useState(0);
  const [totalBars, setTotalBars] = useState(0);
  const [visibleMarkerCount, setVisibleMarkerCount] = useState(0);

  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lastPriceLineRef = useRef<IPriceLine | null>(null);
  const candlesRef = useRef<PreviewCandleDto[]>([]);
  const hasNewerRef = useRef(false);
  const colorsRef = useRef(colors);
  const prefsRef = useRef(chartPrefs);
  const tradesRef = useRef(trades);
  const showMarkersRef = useRef(showMarkers);
  const anchorRef = useRef<PreviewViewportAnchor | null>(null);
  const prevItemKeyRef = useRef<string | null>(null);
  const prevJumpTokenRef = useRef<number | null>(null);
  const prevVolKeyRef = useRef(`${colors.volumeUp}|${colors.volumeDown}`);

  colorsRef.current = colors;
  prefsRef.current = chartPrefs;
  tradesRef.current = trades;
  showMarkersRef.current = showMarkers;

  const applyMarkers = useCallback(
    (bars: readonly PreviewCandleDto[]) => {
      const series = candleSeriesRef.current;
      if (!series) return;
      if (!showMarkersRef.current || tradesRef.current.length === 0 || bars.length === 0) {
        series.setMarkers([]);
        setVisibleMarkerCount(0);
        return;
      }
      const markers = snapTradesToBars(tradesRef.current, bars, colorsRef.current, {
        intervalSec: intervalToSeconds(interval),
        hasNewer: hasNewerRef.current,
      });
      series.setMarkers(markers);
      setVisibleMarkerCount(markers.length);
    },
    [interval],
  );

  useEffect(() => {
    if (!item) {
      setError(null);
      setLoadingInitial(false);
      setLoadedCount(0);
      setTotalBars(0);
      setVisibleMarkerCount(0);
      return;
    }
    if (!containerEl) return;
    const isJump = jumpTarget !== null && prevJumpTokenRef.current !== jumpTarget.token;
    if (prevItemKeyRef.current !== item.key || isJump) {
      anchorRef.current = null;
      prevItemKeyRef.current = item.key;
    }
    prevJumpTokenRef.current = jumpTarget?.token ?? null;
    const pendingAnchor = isJump ? null : anchorRef.current;
    anchorRef.current = null;

    setError(null);
    setLoadingInitial(true);
    setVisibleMarkerCount(0);

    const controller = mountPreviewChart({
      el: containerEl,
      item: {
        venue: item.venue,
        venue_symbol: item.venue_symbol,
        asset_class: item.asset_class,
        display_symbol: item.display_symbol,
      },
      interval,
      pendingAnchor,
      initialBeforeTs: isJump ? jumpTarget?.beforeTs : undefined,
      onCandlesChanged: (bars) => applyMarkers(bars),
      saveAnchor: (anchor) => {
        anchorRef.current = anchor;
      },
      refs: {
        chartRef,
        candleSeriesRef,
        volSeriesRef,
        lastPriceLineRef,
        candlesRef,
        hasNewerRef,
        colorsRef,
        prefsRef,
      },
      cb: {
        setHovered: () => {},
        setIsHovering: () => {},
        setLoadingInitial,
        setLoadingMore,
        setLoadingNewer,
        setError,
        setLoadMoreError: () => {},
        setLoadedCount,
        setTotalBars,
        setSkippedInvalid: () => {},
        setHasMore: () => {},
        setHasNewer: () => {},
        setPrecision: () => {},
      },
    });

    return () => {
      controller.destroy();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- applyMarkers reads live refs; remount only on dataset/interval/jump change
  }, [containerEl, item?.key, item?.venue, item?.venue_symbol, item?.asset_class, item?.display_symbol, interval, jumpTarget?.token, jumpTarget?.beforeTs]);

  useEffect(() => {
    applyMarkers(candlesRef.current);
  }, [applyMarkers, trades, showMarkers, colors.up, colors.down]);

  useEffect(() => {
    const chart = chartRef.current;
    const cs = candleSeriesRef.current;
    const vs = volSeriesRef.current;
    if (!chart || !cs || !vs || !item) return;
    const volKey = `${colors.volumeUp}|${colors.volumeDown}`;
    const recolorVolume = prevVolKeyRef.current !== volKey;
    prevVolKeyRef.current = volKey;
    syncPreviewChartOptions(
      chart, cs, vs, candlesRef.current, item.display_symbol, interval, colors, chartPrefs, recolorVolume,
    );
    lastPriceLineRef.current = syncPreviewLastPriceLine(
      cs, lastPriceLineRef.current, candlesRef.current, colors, hasNewerRef.current,
    );
  }, [colors, chartPrefs, interval, item]);

  return (
    <Card className="flex min-h-0 flex-1 flex-col overflow-hidden bg-card border-border">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-panel-header px-2.5 py-1">
        <span className="text-2xs font-mono font-semibold text-foreground">
          {item ? `${item.display_symbol} · ${interval}` : "Chart Preview"}
        </span>

        <div className="flex items-center gap-1.5 shrink-0">
          {(loadingMore || loadingNewer) && (
            <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
          )}
          {loadedCount > 0 && (
            <span className="text-2xs font-mono text-muted-foreground">
              {loadedCount}/{totalBars} bars
            </span>
          )}
          {trades.length > 0 && (
            <>
              <span className="text-2xs font-mono text-muted-foreground">
                {visibleMarkerCount}/{trades.length} marks
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={onToggleMarkers}
                className="h-6 gap-1 px-2 text-2xs"
              >
                {showMarkers ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
                {showMarkers ? "Markers On" : "Markers Off"}
              </Button>
            </>
          )}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                size="icon"
                variant="outline"
                onClick={onToggleMaximize}
                aria-label={isMaximized ? "Minimize chart preview" : "Maximize chart preview"}
                data-testid="strategy-chart-maximize-btn"
                className="h-6 w-6"
              >
                {isMaximized ? <Minimize2 className="h-3 w-3" /> : <Maximize2 className="h-3 w-3" />}
              </Button>
            </TooltipTrigger>
            <TooltipContent side="bottom" align="end" className="text-xs">
              {isMaximized ? "Restore split view (Esc)" : "Maximize chart preview"}
            </TooltipContent>
          </Tooltip>
        </div>
      </div>

      <div className="relative min-h-0 flex-1 overflow-hidden">
        {!item ? (
          <EmptyState message="Download local market data to preview candles and test strategies." />
        ) : (
          <div ref={setContainerEl} className="h-full w-full" data-testid="strategy-preview-chart" />
        )}

        {item && loadingInitial && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-background/60">
            <Loader2 className="h-5 w-5 animate-spin text-primary" />
          </div>
        )}

        {item && error && !loadingInitial && (
          <div className="absolute inset-0 flex items-center justify-center bg-background/80 p-4 text-xs text-destructive">
            {error}
          </div>
        )}
      </div>
    </Card>
  );
}
