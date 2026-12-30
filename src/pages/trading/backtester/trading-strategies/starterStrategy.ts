export const STARTER_STRATEGY = `import polars as pl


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
