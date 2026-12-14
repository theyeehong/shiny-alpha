"""Date-scoped coverage diagnostics before a long portfolio simulation."""

from shiny_alpha.data.ingestion import utc_now
from shiny_alpha.research.readiness import query_rows
from shiny_alpha.execution.corporate_actions import supported_source_action


def inspect_market(market, *, otc_notices=None):
    c, config = market.connection, market.config
    first, last = market.dates[0], market.dates[-1]
    report = {"schema_version": 1, "created_at": utc_now(), "start": first.isoformat(), "end": last.isoformat(),
              "requested_start": config.start.isoformat(), "requested_end": config.end.isoformat(),
              "benchmark_sessions": len(market.dates), "warnings": [],
              "scope": "All stock rows inside the requested interval, not just selected holdings. Calendar gaps can be halts or missing data; no forward filling or automatic exclusion is applied."}
    c.execute("CREATE OR REPLACE TEMP TABLE diagnostic_prices AS "
        "WITH calendar AS (SELECT date,ROW_NUMBER() OVER(ORDER BY date) AS session FROM bt_calendar) "
        "SELECT p.ticker,p.date,p.close,p.closeadj,p.closeunadj,p.volume,c.session, "
        "LAG(c.session) OVER w AS previous_session,LAG(p.date) OVER w AS previous_date, "
        "LAG(p.close) OVER w AS previous_close,LAG(p.closeunadj) OVER w AS previous_raw "
        "FROM stocks p JOIN calendar c USING(date) WHERE p.date BETWEEN ? AND ? "
        "WINDOW w AS (PARTITION BY p.ticker ORDER BY p.date)", [first, last])
    report["coverage"] = query_rows(c,
        "SELECT COUNT(*) AS rows,COUNT(DISTINCT ticker) AS tickers,MIN(date) AS first_date,MAX(date) AS last_date, "
        "COUNT(*) FILTER(WHERE close IS NULL OR close<=0 OR NOT isfinite(close) OR closeadj IS NULL OR closeadj<=0 OR NOT isfinite(closeadj) "
        "OR closeunadj IS NULL OR closeunadj<=0 OR NOT isfinite(closeunadj)) AS invalid_close_rows, "
        "COUNT(*) FILTER(WHERE volume IS NULL OR volume<0 OR NOT isfinite(volume)) AS invalid_volume_rows "
        "FROM diagnostic_prices")[0]
    gap = "FROM diagnostic_prices WHERE session-previous_session>1"
    report["internal_session_gaps"] = {"count": c.execute("SELECT COUNT(*) " + gap).fetchone()[0],
        "examples": query_rows(c, "SELECT ticker,previous_date,date,session-previous_session-1 AS absent_benchmark_sessions " + gap + " ORDER BY absent_benchmark_sessions DESC,ticker,date LIMIT 20")}
    stale = ("WITH flagged AS (SELECT *,CASE WHEN volume=0 AND closeunadj=previous_raw AND session=previous_session+1 THEN 0 ELSE 1 END AS reset FROM diagnostic_prices), "
             "numbered AS (SELECT *,SUM(reset) OVER(PARTITION BY ticker ORDER BY date) AS run FROM flagged), "
             "runs AS (SELECT ticker,MIN(date) AS first_date,MAX(date) AS last_date,COUNT(*) FILTER(WHERE reset=0) AS unchanged_zero_volume_observations "
             "FROM numbered GROUP BY ticker,run HAVING COUNT(*) FILTER(WHERE reset=0)>=5) ")
    report["stale_price_candidates"] = {"count": c.execute(stale + "SELECT COUNT(*) FROM runs").fetchone()[0],
        "examples": query_rows(c, stale + "SELECT * FROM runs ORDER BY unchanged_zero_volume_observations DESC,ticker LIMIT 20")}
    half = config.source_price_tick / 2
    mismatch = ("FROM diagnostic_prices p JOIN bt_metadata m USING(ticker) "
        "WHERE LEAST(p.previous_raw,p.close,p.previous_close,p.closeunadj)>? "
        "AND ((p.previous_raw-?)*(p.close-?)/((p.previous_close+?)*(p.closeunadj+?))>1.003 "
        "OR (p.previous_raw+?)*(p.close+?)/((p.previous_close-?)*(p.closeunadj-?))<0.997) "
        "AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.action='split' "
        "AND a.ticker IN (p.ticker,m.metadata_ticker) AND a.date>p.previous_date AND a.date<=p.date)")
    parameters = [half] * 9
    c.execute("CREATE OR REPLACE TEMP TABLE diagnostic_factor_changes AS SELECT p.ticker,m.security_id,p.previous_date,p.date,"
        "p.previous_raw*p.close/(p.previous_close*p.closeunadj) AS implied_ratio,"
        "(p.previous_raw-?)*(p.close-?)/((p.previous_close+?)*(p.closeunadj+?)) AS lower_ratio,"
        "(p.previous_raw+?)*(p.close+?)/((p.previous_close-?)*(p.closeunadj-?)) AS upper_ratio " + mismatch,
        [half]*8 + parameters)
    c.execute("CREATE OR REPLACE TEMP TABLE diagnostic_reviews(security_id VARCHAR,event_date DATE,ratio DOUBLE,reason VARCHAR,evidence VARCHAR)")
    reviews = getattr(market, "action_reviews", [])
    if reviews:
        c.executemany("INSERT INTO diagnostic_reviews VALUES(?,?,?,?,?)",
                      [(item.security_id,item.date,item.ratio,item.reason,"; ".join(item.evidence)) for item in reviews])
    matched = ("EXISTS(SELECT 1 FROM diagnostic_reviews r WHERE r.security_id=f.security_id AND r.event_date=f.date "
               "AND f.lower_ratio<=r.ratio+GREATEST(.003,ABS(r.ratio)*.003) "
               "AND f.upper_ratio>=r.ratio-GREATEST(.003,ABS(r.ratio)*.003))")
    for key, condition in (("factor_changes_without_split_rows", "NOT " + matched),
                           ("reviewed_factor_changes", matched)):
        report[key] = {"count": c.execute("SELECT COUNT(*) FROM diagnostic_factor_changes f WHERE " + condition).fetchone()[0],
            "examples": query_rows(c,"SELECT f.* FROM diagnostic_factor_changes f WHERE " + condition + " ORDER BY ticker,date LIMIT 20")}
    report["reviewed_split_policy"] = [{"security_id":item.security_id,"date":item.date.isoformat(),"ratio":item.ratio,
                                        "reason":item.reason,"evidence":list(item.evidence)} for item in reviews]
    conflicts = query_rows(c,
        "SELECT r.security_id,r.event_date,r.ratio AS reviewed_ratio,PRODUCT(a.value) AS source_ratio "
        "FROM diagnostic_reviews r JOIN bt_metadata m ON m.security_id=r.security_id "
        "JOIN actions a ON a.ticker IN (m.ticker,m.metadata_ticker) AND a.date=r.event_date AND a.action='split' "
        "WHERE r.event_date BETWEEN ? AND ? GROUP BY r.security_id,r.event_date,r.ratio "
        "HAVING COUNT(a.value)<>COUNT(*) OR NOT isfinite(PRODUCT(a.value)) "
        "OR ABS(PRODUCT(a.value)-r.ratio)>GREATEST(1e-9,ABS(r.ratio)*1e-7)", [first,last])
    report["reviewed_split_conflicts"] = {"count":len(conflicts), "examples":conflicts[:20]}
    if conflicts:
        report["warnings"].append(f"Source split rows conflict with reviewed split policy: {len(conflicts)}; review the policy before using affected securities.")
    report["action_inventory"] = query_rows(c,
        "SELECT action,COUNT(*) AS rows FROM actions WHERE date BETWEEN ? AND ? GROUP BY action ORDER BY action", [first, last])
    from shiny_alpha.research.action_requirements import inspect_action_requirements
    report['action_requirements']=inspect_action_requirements(market,report['action_inventory'],otc_notices=otc_notices)
    if report['action_requirements']['unmapped_or_unpriced_receiving_rows']:
        report['warnings'].append(f"Receiving-security rows lack a mapped stock price history: {report['action_requirements']['unmapped_or_unpriced_receiving_rows']}; see action_requirements for all cases. No buyer-common or cash substitute was used.")
    terminals = ("WITH events AS (SELECT DISTINCT a.ticker,a.date FROM actions a JOIN bt_metadata m "
        "ON a.ticker IN (m.ticker,m.metadata_ticker) WHERE a.date BETWEEN ? AND ? AND a.action IN "
        "('delisted','bankruptcyliquidation','regulatorydelisting','voluntarydelisting','acquisitionby','mergerto') "
        "AND NOT EXISTS(SELECT 1 FROM actions b WHERE b.ticker=a.ticker AND b.date=a.date AND b.action IN "
        "('acquisitioncash','acquisitionstock','acquisitioncashusd','acquisitioncommon','acquisitionpreferred','acquisitionwarrant'))) ")
    report["terminal_events_needing_outcomes"] = {"count":c.execute(terminals+"SELECT COUNT(*) FROM events",[first,last]).fetchone()[0],
        "examples":query_rows(c,terminals+"SELECT * FROM events ORDER BY date,ticker LIMIT 20",[first,last])}
    if report["terminal_events_needing_outcomes"]["count"]:
        report["warnings"].append(f"Terminal events without same-date exact receipt rows: {report['terminal_events_needing_outcomes']['count']}; final market capitalization is not liquidation proceeds. Held outcomes still require explicit consideration/timing review.")
    report["unsupported_action_types"] = [row for row in report["action_inventory"]
                                           if not supported_source_action(str(row["action"] or "").lower())]
    unresolved_counts=report['action_requirements']['source_type_counts']
    report['unsupported_action_types']=[{'action':row['action'],'rows':unresolved_counts[row['action']]}
        for row in report['unsupported_action_types'] if row['action'] in unresolved_counts]
    if report["unsupported_action_types"]:
        labels = ", ".join(str(row["action"]) for row in report["unsupported_action_types"][:20])
        report["warnings"].append(f"Source action types needing explicit handling are present: {labels}. Future selected holdings can still stop on these events; an inventory warning does not resolve them.")
    for key, label in (("internal_session_gaps", "Internal benchmark-session gaps"),
                       ("stale_price_candidates", "Unchanged zero-volume price runs"),
                       ("factor_changes_without_split_rows", "Price-factor changes without a matching source split row")):
        if report[key]["count"]:
            report["warnings"].append(f"{label}: {report[key]['count']}; inspect examples before interpreting coverage.")
    if report["coverage"]["invalid_close_rows"] or report["coverage"]["invalid_volume_rows"]:
        report["warnings"].append("Invalid price/volume observations exist; existing candidate and held-position checks still apply.")
    if (first - config.start).days > 7 or (config.end - last).days > 7:
        report["warnings"].append("Benchmark coverage truncates the requested interval by more than seven calendar days. Review actual start/end dates before comparing results.")
    report["status"] = "complete_with_warnings" if report["warnings"] else "complete"
    c.execute("DROP TABLE diagnostic_prices")
    c.execute("DROP TABLE diagnostic_factor_changes")
    c.execute("DROP TABLE diagnostic_reviews")
    return report
