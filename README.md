# US Treasury Fiscal Data, Interest Rates & FX Monitor

Read official [Fiscal Data](https://fiscaldata.treasury.gov/api-documentation/) observations and compare each series with its previous available period. Useful for a scheduled dashboard or a CSV export. No Treasury API key required.

## Example input

```json
{"dataset":"avg_interest_rates","security":"Treasury Bills","daysBack":180,"maxItems":5}
```

Choose `avg_interest_rates` (monthly average rates by security), `debt_to_penny` (total outstanding public debt by reporting day), `rates_of_exchange` (Treasury reporting rates, generally quarterly), or `all` (default, round-robin in that order). Records are newest first within each dataset. Treasury reporting rates can be revised and do not represent live market quotes.

- `daysBack` defaults to 365 calendar days including today UTC (1–36500). `startDate` in YYYY-MM-DD overrides it. Both endpoints are inclusive.
- `currency` matches an exact FX currency name such as `Yen`. `security` matches an exact interest-rate security description. Each applies only to its corresponding dataset. Use Treasury labels and spelling.
- `maxItems` limits the entire output to 1–10000 observations (default 100). Short windows or unmatched filters can return no rows. Extra pages may be fetched to find comparison periods. Requests are sequential, spaced at least half a second apart and retried up to three times on transient failures.

## Reading results

The default Apify dataset contains `dataset`, `series`, `recordDate`, `value`, `valueExact` (decimal string for lossless amounts), `unit`, `previousDate`, `delta` and `sourceUrl`. Use dataset, series and date together as a unique key. The most recent effective FX revision wins for each date. Delta equals the current value minus the preceding same-series observation inside the window, in percentage points, USD or currency units per USD. Missing values or comparisons yield null deltas. For example, 4.10 percent after 4.00 percent yields a delta of 0.10 percentage points.

## Pay per event

Proposed Console event `record-monitored` (Record monitored): **$0.003 per unique Treasury observation per run**. At that rate, 100 observations would cost $0.30 in event charges. Empty results incur no event charges. The same observation can be charged again in a later run. Check the published Pricing tab for actual rates. Local runs skip billing.

## Development

Use Python 3.12. Install with `python -m pip install -r requirements.txt pytest`, run offline tests with `python -m pytest -q`, then run `python main.py` for a live fetch. Local input can be supplied in `storage/key_value_stores/default/INPUT.json`. Local runs and non-PPE runs skip charging. The optional `record-monitored` hook uses a stable observation key and checks the platform event allowance before each charge. Charging and dataset writes are separate operations.

MIT licensed. Independent project, unaffiliated with the U.S. Treasury.

[RannyX on Apify](https://apify.com/rannyx) · [Live data monitors](https://rxlee123.github.io/#apify) · [7-in-1 Developer Suite ($49)](https://rxlee3.gumroad.com/l/memccg)
