# Corporate actions and reviewed price-factor anomalies

See [the follow-up audit](action_followup.md) for additional supported cases,
historical FX inputs, complete settlement reviews and the remaining data defects.

This update separates documented changes in **traded listing units** from
metadata changes. Generic dispatch now recognizes exact native USD acquisition
cash and exact common/preferred/warrant receipts, merger relationship aliases,
bankruptcy/liquidation and voluntary/regulatory delisting markers. Each receipt
uses its own documented target/receiving listing units. A preferred share or
warrant cannot be replaced by the buyer's common share or a guessed cash value.
Receiving securities still need mapped, usable actual prices. A terminal marker
without consideration remains an unresolved outcome.

These contracts were checked against ACTIONTYPES definitions in the supplied
snapshot's descriptions table. Estimated, best-effort, election, alternative,
foreign-currency and scheduled-distribution packages remain unsupported; their
timing, currency or allocation cannot safely be inferred from the action name.
Exact native receipts are routed using the provider's last-trade-date contract,
at the following benchmark session's open. Actual delivery/settlement lags,
security-specific taxes, fractional rounding and cash-in-lieu are not modeled.

Legacy cash plus identical native USD cash is credited once; the same applies
to a single identical legacy stock/common pair. Conflicting or ambiguous
overlapping packages stop rather than double-pay. Separate exact security legs
are additive. Source names are retained in the normalized action's reason.

`adrratiosplit` describes the underlying-share ratio (`sharefactor`) and alone
does not multiply traded units. For example, AMAM's October 12, 2023 conversion
exchanged one common share for one traded ADS, despite a separate 1/7 underlying
ratio event. See [Nasdaq's conversion notice](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2023-583)
and [the issuer filing](https://www.sec.gov/Archives/edgar/data/1990550/000095017023062916/R7.htm).
An actual ADS split still needs a separate source or reviewed split and must
pass the existing price-factor/precision guard.

## The original ten warnings

The local 2000-01-03 through 2025-12-31 preflight inspected 40,155,923 price
observations across 19,083 tickers. The reviewed overlay explains two of its
ten missing-source-split candidates. Eight remain unresolved. Counts refer to
this snapshot/interval and may differ for a newly downloaded full-history run.

| Security / date | Apparent ratio | Finding / treatment |
| --- | ---: | --- |
| CRRSQ / 2001-06-28 | 1.329669 | Nearby name change, no matching supplied split; unresolved. |
| CRRSQ / 2006-04-03 | 0.2 | Source split is April 7 and factors move on both dates; moving the action alone is unsafe. |
| GHI / 2022-12-28 | 1.010460 | Source split/distribution and OCC ex-date are December 29; price-factor timing conflict remains. |
| NJDCY / 2016-05-02 | 0.25 | Exchange transition; issuer reports the ADR ratio remained unchanged. No 0.25 traded-unit split is applied. |
| PCRFY / 2000-12-11 | 10 | Reviewed missing 10-for-1 ADS split, supported by issuer filing. |
| SDON / 2004-04-06 | 0.2 | Bankruptcy/delisting and symbol transition; unit/terminal outcome unresolved. Market cap is not per-share cash. |
| SPDC / 2016-04-20 | 0.0625 | Nearby bankruptcy/delisting, no documented split; unresolved. |
| SSFN / 2008-10-13 | 1.102501 | Previous session already reflects supplied 1.05 split; later additional factor unexplained. |
| SSLI / 2003-04-08 | 0.907060 | Factor change after earlier supplied 1.05 split; unresolved. |
| YI / 2025-01-24 | 0.100107 | Reviewed missing 1-for-10 reverse ADS split (ratio 0.1); source rounding interval includes 0.1. |

Primary evidence for PCRFY: [issuer 2001 Form 20-F](https://www.sec.gov/Archives/edgar/data/63271/000095012301504888/y51489e20-f.htm).
For YI: [Nasdaq notice](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-22)
and [depositary notice](https://www.adrbny.com/content/dam/adr/documents/corporate-actions-dr/files/AD2000098.pdf).
For NJDCY: [Nidec's fiscal 2015 report](https://www.nidec.com/files/user/www-nidec-com/ir/library/reports/archive/FY15_en.pdf).
For GHI: [OCC memo 51648](https://infomemo.theocc.com/infomemos?number=51648).

## Applying reviews

`configs/data/action_reviews.toml` contains versioned, sourced missing-split
records keyed by permanent security identity and effective date. The ticker is
a readable label, not the matching key. The engine applies the records
automatically to matching data; it never rewrites raw or normalized prices.

- Matching source split: do not apply a second split.
- Conflicting source split: report the conflict in preflight and stop if used.
- No source split: inject the sourced reviewed action; the normal held-price
  factor check still has to pass. The overlay does not suppress that check.
- Different permanent identity: do not apply the review, even if symbols match.

New backtest manifests record the review contents and file SHA-256. A policy
change during a backtest prevents complete-run publication. Review reasons and
evidence flow into split action ledgers; independent accounting replay checks
the resulting share arithmetic. Existing saved runs remain unchanged. Rerun
affected experiments to use the expanded handling.

To add another correction, first establish security identity, traded-unit
ratio, effective date and primary-source evidence. If only the source price
factor suggests a ratio, retain the warning. Unknown terminal outcomes need
researched consideration, not a last-quoted-price liquidation. No exclusions,
invented cash or price repairs were added for the remaining eight cases.
