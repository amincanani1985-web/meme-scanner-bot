# Paper-trading strategy and data-quality audit

**Audit date:** 2026-12-13  
**Repository:** `amincanani1985-web/meme-scanner-bot`  
**Scope:** isolated paper account ledgers and the latest completed GitHub Actions cycle. The committed data snapshot is from 2026-12-13 02:22 UTC.  
**Safety:** research and paper trading only. No live order path or trading threshold was enabled by this audit.

## Executive result

The software checks pass, but the current strategy is not profitable on the available evidence. No entry threshold or exit configuration passed the repository's chronological training/holdout gates. The right next step is to improve the quality and continuity of recorded quote paths, then collect more prospective paper observations. No trading parameters were changed.

## 1. Closed paper-trade ledger

Source: `paper_account/trades_log.csv` and `paper_account/state.json`.

| Metric | Result |
|---|---:|
| Closed paper trades | 71 |
| Profitable trades | 16 (22.5%) |
| Losing trades | 55 |
| Net paper PnL | -$34.3321 |
| Initial equity | $1,000.00 |
| Current equity | $965.6679 |
| Drawdown from initial equity | 3.43% |
| Progress toward 200 completed paper trades | 71 / 200 |

### Exit-reason contribution

| Exit reason | Trades | Winners | Net PnL |
|---|---:|---:|---:|
| Hard stop loss | 18 | 0 | -$36.4906 |
| Max-hold timeout | 47 | 14 | +$6.5434 |
| Trailing stop | 6 | 2 | -$4.3849 |
| **Total** | **71** | **16** | **-$34.3321** |

The hard-stop cohort explains more than the total net loss; the other exit types partly offset it. Several token-level losses approach -100%, despite the nominal -10% hard-stop trigger. The stop is evaluated against the next observed quote, not guaranteed execution at the stop price. A fast price gap or disappearing liquidity can therefore produce a much worse token-level exit. Position sizing in the paper scanner is capped at 0.5% of account equity per position, which limits the dollar impact in this ledger, but does not make the exit price reliable.

## 2. Entry-score observations

The standard paper strategy has 58 scored observations; the separate whale-gated cohort has 13. The standard strategy's chronological 70/30 split contains 40 training and 18 holdout observations.

No tested threshold from 60 through 90 produced positive net average PnL in both training and holdout. Examples after the configured 1% additional round-trip fee reserve:

| Minimum score | Training n / mean net PnL | Holdout n / mean net PnL |
|---|---:|---:|
| 60 | 40 / -10.89% | 18 / -7.60% |
| 70 | 29 / -11.35% | 17 / -7.72% |
| 80 | 12 / -11.60% | 11 / -11.47% |
| 85 | 6 / -3.97% | 5 / -16.57% |
| 90 | 4 / -12.30% | 2 / -53.39% |

The higher-score samples are too small to support a threshold change. The persisted adaptive-learning state correctly remains at the conservative baseline threshold of 80 with status `no_validated_candidate`.

## 3. Shadow outcomes

Source: `paper_account/shadow_observations.csv`.

There are 3,376 recorded shadow outcome labels spanning 2026-10-22 through 2026-12-13. These labels are useful diagnostics, but should not be treated as 3,376 guaranteed independent token samples. A chronological 70/30 split gives 2,363 earlier observations and 1,013 later observations.

After applying the same 1% additional fee reserve used by the strategy validator, all tested minimum-score thresholds remained net-negative on the later segment:

| Minimum score | Holdout n | Mean net PnL | Net profit factor |
|---|---:|---:|---:|
| 50 | 529 | -8.84% | 0.22 |
| 60 | 297 | -10.01% | 0.19 |
| 70 | 157 | -10.89% | 0.19 |
| 80 | 64 | -11.92% | 0.21 |
| 85 | 25 | -7.89% | 0.35 |
| 90 | 9 | -18.21% | 0.00 |

This does not support raising the score threshold as a standalone fix. The result is consistent across the broad thresholds, and the most selective buckets have small samples.

## 4. Exit-path backtest and quote-data quality

Latest completed research run: GitHub Actions run `49055376676` on 2026-12-13.

- Quote paths received: 2,849.
- Quality-usable paths: 69.
- Chronological training / holdout: 48 / 21.
- Joint entry/exit combinations examined: 2,511.
- Selected exit configuration: none.
- Final status: `no_profitable_training_candidate`.
- 2,760 paths were rejected for at least one sample gap above the 240-second quality limit; other rejections involved too few samples or insufficient path duration.
- Across observed path gaps, the median was 30.29 seconds, but the maximum was 49,417.80 seconds. Long interruptions make many otherwise recorded paths unusable for the strict replay test.

The backtest did not find an exit rule that was profitable in training, so there is no justified stop/hold/trailing parameter change to deploy. The 69 usable paths are also too few to justify broad conclusions about future profitability.

## 5. Operational improvement applied in this branch

The last completed trading-cycle run took approximately 7 minutes, while the scheduled cadence is every 5 minutes. Its 10-pass test step took about 60 seconds and the deterministic scenario lab about 82 seconds. Those are validation tasks, not market-data collection tasks, and the repository already has separate CI/validation workflows for code changes.

This branch therefore gates both long validation steps to `pull_request` and `push` events. Scheduled and manual operational cycles can spend that time on isolated paper monitoring and observed-quote capture instead. Based on the measured run, this removes about 142 seconds of fixed work; the expected cycle time is approximately 4 minutes 40 seconds if the other steps take the same time. This is an estimate, not a measured post-change result.

No scanner threshold, position size, stop-loss, trailing-stop, or live-trading behavior was changed.

## 6. Next acceptance gates

1. Confirm the scheduled workflow completes without queueing behind the next five-minute trigger.
2. Measure the percentage of new prospective quote paths that meet the 9-sample, 900-second duration, and 240-second maximum-gap requirements.
3. Build a larger prospective cohort tagged at entry; do not mix it with untagged historical paths for candidate selection.
4. Require a profitable training segment and a separate untouched chronological holdout after slippage and fee assumptions.
5. Continue toward 200 completed quote-backed paper trades; do not synthesize trades to reach the target.
6. Keep live trading disabled until all validation gates pass and are reviewed.

**Conclusion:** the immediate engineering priority is better prospective data continuity, not another indicator or a looser entry/exit threshold. The present evidence does not justify real-money trading.


## 7. Implementation verification

The workflow-safety test was added first and failed against the old workflow as expected. After the event gates were added:

- Scanner CI: 277 tests passed in 10 consecutive runs.
- Scanner validation: full unit suite passed in 3 runs.
- Trading-cycle pull-request workflow: passed, including the deterministic scenario lab and stored-data research smoke test.
- The two validation steps remain active for pull requests and code pushes; scheduled/manual operational cycles skip them.

The PR is open and has not been merged. Therefore the shorter scheduled-cycle runtime is an expected result based on the measured 142-second reduction, not yet a production measurement. The main branch's scheduled behavior remains unchanged until merge.
