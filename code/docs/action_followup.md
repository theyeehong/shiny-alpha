# Corporate-action follow-up: implemented handling and open data defects

Use the snapshot preflight for the current corporate-action and factor counts.
The remaining cases require corrected source data or additional primary
evidence. The backtest stops on an unresolved held outcome.

## Implemented

- SPAC merger and unit-separation records are informational for the current
  common listing named in the source ticker field. They do not create warrants
  or convert a position in a prior unit ticker. Split-factor guards still run.
- Exact special-security receipts use their actual receiving listing and
  require a real price, alongside the existing common/preferred/warrant legs.
- A verified `equitycancellation` removes original equity for zero consideration
  on its legal date. It does not credit creditor-issued replacement equity.
  A terminal event or missing mark before that date is still unresolved; no
  stale-price carrying policy was added.
- Complete settlement reviews pin the source economic legs by permanent
  identity/date and specify final USD/security receipts with primary evidence.
  A missing, changed or additional source leg stops. These reviewed receipts
  use an explicit effective date; they are not blindly postponed one session.
- Both Fox share classes use the filed passive no-election allocation of
  0.4517 Disney shares per Fox share on March 20, 2019. Offered cash is excluded.
  [Disney's filed final allocation](https://www.sec.gov/Archives/edgar/data/1001039/000095015719000307/form8k.htm)
  distinguishes the mixed payout for cash electors from the stock/no-election
  route. The two records live in `configs/data/settlement_reviews.toml`.
- Liberty Ventures Series A (`LVNTA`) was redeemed after the March 9, 2018
  close at one GCI Liberty Class A share per share held. The reviewed
  settlement matches Sharadar's delisting and relationship rows and credits
  `GLIBA1` on March 12, the first regular session for the successor.
  [SEC filing](https://www.sec.gov/Archives/edgar/data/1099636/000110465918017988/a18-8364_6sc13da.htm)
  · [Nasdaq corporate action alert](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2018-36)
- Reviewed action ticker aliases route existing rows to the holding's
  permanent security ID after matching the source ticker and issuer. An
  identical action under both labels is applied once. Conflicting amounts
  stop the run. In the supplied snapshot, the prices use `MERCQ` and the
  actions use `MERC` for Mercer International. This routes the December 20,
  2022 dividend of USD 0.075 per share through the usual accounting.
  [Issuer dividend announcement](https://mercerint.com/news/mercer-international-inc-reports-third-quarter-and-nine-months-2022-results-and-announces-quarterly-cash-dividend-of-0-075/)
- Exact native CAD/EUR/GBP/HKD/SGD cash can be converted with local historical
  FX reference data. A complete documented default-EUR/alternative-stock-and-
  warrant package uses the passive default cash route, excluding alternatives.
  This is a labeled research FX scenario, not a reconstructed broker payment.

New backtests hash settlement policies and FX inputs, record the selected
policy, and fail publication if inputs change. Independent ledger replay covers
the new informational and cancellation events as well as ordinary receipts.

## Announced exchange exits

`configs/data/otc_notices.toml` stores reviewed notices by Sharadar
`permaticker`. Each record gives the New York publication date or timestamp, the last
exchange session and a source for each. Sharadar `actions.date` describes the
action date. `events` supplies SEC filing dates and item codes. An item-code
row by itself cannot establish the announced venue or the notice timing.

Starting with the first benchmark session after the New York publication
date, the equity engine blocks buys and attempts to sell any holding at the
open. A reviewed OTC notice can opt in to the same session's open when an
exact public timestamp precedes 9:30 a.m. Eastern. The opening bar must have
a usable price and positive reported daily volume. The last exchange session limits execution. A missed sale leaves
the shares and any unresolved outcome subject to the held-price and
corporate-action checks. Orders use the usual fees and slippage. Runs record
the notice kind, file hash and evidence. For a reviewed spinoff, the notice
gives an exit deadline and an explicit date when buys can resume. This is
a temporary trade restriction; the parent can remain listed throughout.

- Sears Holdings (SHLDQ) uses `announced_spinoff`. Sears announced the
  Orchard distribution on December 12, 2011 and expected separate
  regular-way and ex-distribution markets from December 14. The rule
  exits at the December 13 open and blocks buys until the January 3, 2012
  open. Sharadar dates the common receipt December 27, before its first
  OSHWQ quote on January 3, and lacks the accompanying OSHSP preferred
  series. No stock receipt, interim mark or cash payout is inferred.
  [Sears announcement](https://www.searsholdings.com/press-releases/pr/424)
  · [Orchard SEC filing](https://www.sec.gov/Archives/edgar/data/896842/000119312512498617/d427483d10q.htm)

- PVT (Sharadar label KLDI) uses `announced_otc_move`. Its notice was public
  December 17, 2019, so the first eligible sale is the December 18 open.
- Veradigm (MDRX, permanent ID `195957`) uses `announced_otc_move`. The
  8-K describing the expected OTC move was public at 7:07:57 a.m. Eastern
  on February 28, 2024. Sharadar has a USD 6.98 opening price on that final
  Nasdaq session. Trading was suspended February 29.
  [EDGAR acceptance time](https://www.sec.gov/Archives/edgar/data/1124804/000119312524049131/0001193125-24-049131-index.htm)
  Â· [Veradigm 8-K](https://www.sec.gov/Archives/edgar/data/1124804/000119312524049131/d773269d8k.htm)
  Â· [Nasdaq delisting determination](https://www.sec.gov/Archives/edgar/data/1124804/000135445724000297/mdrxdelistreason.txt)
- Soaring Eagle Acquisition units (SRNGU) use `announced_unit_retirement`.
  The September 14, 2021 approval announcement scheduled the business
  combination for September 16. The options clearing notice lists unit
  separation on September 17. The policy can sell a held unit at the
  September 15 open. [Issuer announcement](https://www.sec.gov/Archives/edgar/data/1830214/000119312521272404/d213862dex991.htm)
  · [OCC notice](https://infomemo.theocc.com/infomemos?number=49266)
- International Steel Group (ISG1) uses `announced_merger_election`. Shareholder
  approval of the Mittal merger was announced April 12, 2005. The first eligible
  exit is the April 13 open and April 15 was the last exchange session. The USD
  42 cash election was subject to proration. The default stock allocation was
  confirmed April 22. [Shareholder approval](https://www.sec.gov/Archives/edgar/data/1041989/000095012305004397/y07776exv99w1w1.htm)
  · [Closing and election terms](https://www.sec.gov/Archives/edgar/data/1041989/000095012305004636/y07776bbe425.htm)
  · [Final allocation](https://www.sec.gov/Archives/edgar/data/1041989/000095012305004879/y08082exv99w1w1.htm)
- Unocal (UCL1, permanent ID `120842`) uses `announced_merger_election`.
  The revised election materials dated July 22, 2005 confirm the August 9
  deadline. The policy uses July 25, when Unocal filed the proxy supplement,
  as the public information cutoff.
  The cash election at USD 69 per share was subject to proration. The first
  eligible exit was the July 26 open; the rule also blocks later entries.
  August 10 was the final NYSE session with a Sharadar price, and the NYSE
  reported suspension on August 11.
  [Election materials](https://www.sec.gov/Archives/edgar/data/716039/000095012305008878/y11058d2defa14a.htm)
  · [Filing date confirmation](https://www.sec.gov/Archives/edgar/data/716039/000071603905000102/f10q205.txt)
  · [Suspension documentation](https://www.sec.gov/files/divisions/corpfin/cf-noaction/unocal102105-incoming.pdf#page=2)
- AV Homes (AVHI1) uses `announced_merger_election`. The September 26, 2018
  shareholder approval activates the policy at the September 27 open.
  The USD 21.50 cash election was subject to proration. October 1 was the
  final session with a Sharadar price, and the issuer reported a trading
  suspension on October 2. [Shareholder approval](https://www.sec.gov/Archives/edgar/data/39677/000119312518284632/d600857dex991.htm)
  · [Closing and suspension filing](https://www.sec.gov/Archives/edgar/data/39677/000119312518291002/d630320d8k.htm)
- Enfusion (ENFN) uses the April 2, 2025 election deadline announcement.
  The first eligible exit is the April 3 open. The final exchange session was
  April 17. [Election notice](https://www.sec.gov/Archives/edgar/data/1868912/000110465925031194/tm2511071d1_ex99-1.htm)
  · [Closing and suspension filing](https://www.sec.gov/Archives/edgar/data/1868912/000110465925036869/tm2512751d1_8k.htm)
- The same policy covers CLDB, ICBK, SDPI, PARAA, OPOF, BRKL1, FL, ARIS2 and ZK
  using the announcements and final exchange sessions in
  `configs/data/otc_notices.toml`.
  ZK's November 21 notice preceded the last exchange session. The depositary
  published a USD 26.82 net cash amount per non-electing ADS with anticipated
  payment on January 2, 2026, after the legal close. [ZK election notice](https://www.sec.gov/Archives/edgar/data/1954042/000110465925114721/tm2531845d1_ex99-1.htm)
  · [Depositary notice](https://www.adrbny.com/content/dam/adr/documents/corporate-actions-dr/files/AD2000300.pdf)

## Reviewed price corrections

- AXON (permanent ID `196511`): on June 18, 2025, both Sharadar close
  fields read USD 770.79, but the fully adjusted close reads USD 770.735.
  The difference is isolated to that session and there is no nearby
  corporate action. The backtest view corrects only that adjusted value
  when the source row matches the review. No cash or shares are created.
  [Axon's 2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1069183/000162828026011360/axon-20251231.htm)

- BALY (permanent ID `111068`): on June 18, 2025, Sharadar reports USD
  10.08 for both the raw and split-adjusted close and USD 10.04 for the
  fully adjusted close. The three fields agree on the adjacent sessions.
  Bally's reported no cash dividends for the quarter. The backtest view
  corrects the fully adjusted close to USD 10.08 when the source row
  matches the review. [Bally's June 2025 Form 10-Q](https://www.sec.gov/Archives/edgar/data/1747079/000174707925000116/baly-20250630.htm)

## Additional verified settlements

- Forest Laboratories (FRX1, permanent ID `199710`) stopped trading after
  June 30, 2014. The Actavis merger converted each share without a valid
  election into USD 26.04 and 0.3306 Actavis shares before the July 1 open.
  Sharadar carries the recipient under AGN (permanent ID `191420`). The
  USD 86.81 source row is the separate cash election. The backtest uses its
  existing fractional-share convention instead of cash in lieu of fractions.
  [Forest closing filing](https://www.sec.gov/Archives/edgar/data/38074/000119312514259565/d749194d8k.htm)
  · [No-election terms](https://www.sec.gov/Archives/edgar/data/1578845/000119312514253429/d751074d425.htm)

- Legacy Primo Water (PRMW1, permanent ID `194450`) merged with Cott on
  March 2, 2020. Under section 2.7(e) of the merger agreement, shares
  without a valid election received USD 5.04 and 0.6549 Cott common
  shares per legacy Primo share. Sharadar carries Cott's price history
  under PRMB (permanent ID `197824`) and records the separate USD 14.00
  cash election. The review applies the passive holder's mixed payout at
  the March 3 opening, following Sharadar's March 2 terminal date.
  [Merger agreement](https://www.sec.gov/Archives/edgar/data/884713/000119312520040656/d868352d424b3.htm)
  · [Closing announcement](https://www.sec.gov/Archives/edgar/data/1365101/000119312520058174/d878483dex99a5k.htm)

- Sprint PCS Series 1 (PCS1, permanent ID `110421`) stopped trading after
  April 22, 2004. The next morning each share automatically converted into
  0.50 Sprint FON Series 1 shares, carried as S2 (permanent ID `199250`) in
  Sharadar. The review matches the delisting and metadata rows before adding
  the missing stock receipt. A fractional entitlement uses the existing
  fractional-share convention; Sprint paid cash in lieu of fractions, which
  the simulator does not model.
  [Conversion notice](https://www.sec.gov/Archives/edgar/data/101830/000119312504031699/dex99.htm)
  · [Completed conversion](https://www.sec.gov/Archives/edgar/data/101830/000010183004000259/spr10q_1q04.txt)
- OBDE converted to 0.9779 OBDC shares per share at the January 13, 2025
  merger. January 10 was the last trading session. [Closing filing](https://www.sec.gov/Archives/edgar/data/1807427/000162828025001248/obde-20250113.htm)
- EVBN converted to 0.91 NBTB shares per share after the May 2, 2025 close.
  The next session was May 5. [NYSE notice](https://www.sec.gov/Archives/edgar/data/842518/000114331325000023/ruleprovisionnotice.htm)
- STRR1 converted to 0.23 shares of Hudson Global per share before the
  August 22, 2025 open. The recipient trades in Sharadar's history as STRR,
  permanent ID `195464`. [Closing filing](https://www.sec.gov/Archives/edgar/data/1210708/000119312525185799/d931756d8k.htm)
  · [Nasdaq notice](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-434)

The existing simulator carries fractional stock receipts as shares. Broker
cash-in-lieu amounts and payment dates can differ from the simulated marks.

## Sonnet split-factor reviews

Sharadar stores the price history as SONN1 and the split rows under SONN.
Four dated reviews bind the verified ratios to permanent ID `196097`.
The 2020 change still requires corrected timing. The supplied price factor
changes on April 1, ahead of the April 2 start of trading under SONN.
The split reviews leave all original source records intact. [2017 Nasdaq notice](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2017-111)
· [2022 issuer notice](https://www.sec.gov/Archives/edgar/data/1106838/000149315222026021/ex99-1.htm)
· [2023 issuer notice](https://www.sec.gov/Archives/edgar/data/1106838/000149315223031072/ex99-1.htm)
· [2024 Nasdaq notice](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2024-455)
· [2020 trading announcement](https://www.sec.gov/Archives/edgar/data/1106838/000149315220005741/ex99-1.htm)

## FX reference input

The optional file is `data/reference/fx_usd.csv`. No live FX request is made.
Columns must be exactly:

```csv
date,currency,usd_per_unit,evidence,available_date
```

Use ISO dates, an uppercase supported currency, a positive **USD per one foreign
currency unit** rate and a primary-source HTTPS link. `available_date` is when
the observation was published/known; it cannot precede its observation date.
The resolver uses the latest observation both observed and available by the
source event date, at most seven calendar days old. Future observations, later
publications, duplicate currency/date rows and nonpositive rates are rejected.
Direct Python fixtures omitting `available_date` assert same-day availability;
imported CSVs must explicitly supply it. No sample market rates are shipped.

The gross foreign consideration is converted at that reference for the
warehouse-date research scenario. Actual depositary rates, payment dates,
currency balances and conversion fees remain separate execution assumptions.
Missing FX stops an affected held event with a named missing-input error.
An earlier unheld or not-yet-effective terminal event does not demand future FX.

## The remaining eight factor cases

| Case | Evidence / conflict | Required before a correction can be applied |
| --- | --- | --- |
| CRRSQ, 2001-06-28 | The predecessor filing describes a Panama subsidiary distribution of one child share per three parent shares, with June 22 record date and July divestiture. This is not evidence of a 1.329669 parent stock split. | Verified ex-date, child identity/valuation and corrected daily adjustment/quote history. |
| CRRSQ, 2006-04-03 | Issuer filing gives April 3 for the 1-for-5 reverse split; source split is April 7, with factor changes on both dates. | Reconciled price-unit history and source action date; merely adding or moving one action can double-apply the split. |
| GHI, 2022-12-28 | Supplied split/distribution and OCC ex-date are December 29; the price factor changes December 28. | Corrected daily prices/adjustment timing, with verified executable raw quotes. |
| NJDCY, 2016-05-02 | Issuer keeps one-quarter common share per ADS across the NYSE/OTC move. Its May ADS range is also inconsistent with the supplied price levels. | Correct raw/adjusted listing-unit series; a fictitious 0.25 split would mask the error. |
| SDON, 2004-04-06 | Sandston filing confirms April 1 name change and 1-for-5 reverse split; supplied factors change April 6 alongside bankruptcy/delisting markers. Issuer continued reporting afterward. | Correct split timing, daily raw units and terminal/coverage metadata. No liquidation cash is established by market cap. |
| SPDC, 2016-04-20 | Filed going-private plan describes a 1-for-16 reverse split and holder-level fractional cash. Planned dates differ across filings; supplied factor moves April 20. | Confirmed effective date, holder rounding/cash terms, corrected prices and terminal outcome. A proposed plan alone is insufficient. |
| SSFN, 2008-10-13 | Source already reflects its 1.05 action on October 10; then an additional 1.1025 adjustment appears. Issuer documents a single 5% dividend payable November 17. | Correct daily adjustment and raw quote history, rather than another invented split. |
| SSLI, 2003-04-08 | Issuer confirms a 5% stock dividend issued April 10; source has an April 2 action and an unexplained later factor reversal. | Verified ex-date and corrected raw/adjusted prices; payment date cannot substitute for ex-date. |

Primary references:

- [CRRSQ predecessor subsidiary distribution](https://www.sec.gov/Archives/edgar/data/943110/000114420404000403/v01278_10ksb.txt)
- [CRRSQ April 3 reverse split](https://www.sec.gov/Archives/edgar/data/943110/000094311008000003/form10.htm)
- [GHI OCC memo](https://infomemo.theocc.com/infomemos?number=51648)
- [Nidec issuer report, ADS ratio and monthly prices](https://www.nidec.com/files/user/www-nidec-com/ir/library/reports/archive/FY15_en.pdf)
- [Sandston April 1 restructuring and reverse split](https://www.sec.gov/Archives/edgar/data/892832/000114420405009813/v15090_10ksb.txt)
- [Speed Commerce filed plan and fractional treatment](https://www.sec.gov/Archives/edgar/data/911650/000143774916027221/ex99-a3.htm)
- [Stewardship dividend correction](https://www.sec.gov/Archives/edgar/data/1023860/000091431708002641/form8ka-95442_ssfn.htm)
- [Southern Security stock dividend](https://www.sec.gov/Archives/edgar/data/109747/000009631304000226/secnat13e.txt)

## Reviewing all remaining action cases

`preflight.json` now includes `action_requirements.cases`, listing each affected
ticker/permanent identity/date, exact source rows and required missing inputs.
It records verified packages in `reviewed_settlements` and public notices with
a usable opening quote before the event in `reviewed_exit_notices`. The quote
check uses the same raw price and volume criteria as execution. This is
coverage under the exit policy. If the portfolio still holds shares when the
action occurs, the ordinary held-action checks apply. Other cases include
incomplete packages, estimates, historical FX, scheduled receipts, depositary
payment dates, holder qualifications and unmapped or unpriced receiving classes.

```bash
shiny-alpha preflight "$SNAPSHOT_ID" \
  --universe sp500 --strategy momentum --allocation inverse_volatility
```

The same inventory runs automatically in `data-pipeline` and before backtests.
Counts cover all stocks in the requested benchmark interval, including stocks
never selected by the strategy. No affected stocks or original source rows
were silently excluded. Some recognized terminal markers still lack complete
outcomes; the separate terminal inventory remains a coverage warning.

Remaining cases need evidence/data, not an automatic success flag. In
particular, estimates explicitly describe unresolved components; unpaid CVRs,
notes and later distributions cannot be assigned zero or an invented market
value. A complete multi-date entitlement/payment/valuation model is still
needed for those schedules. Supply corrected vendor data or a complete sourced
settlement review, then rerun the checks and affected experiments.
