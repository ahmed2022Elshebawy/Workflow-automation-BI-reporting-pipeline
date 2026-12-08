-- Per-branch volume, SLA performance and live backlog. Ordered by current volume.
-- Params: :as_of, :window_days, :branch_code
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, make_interval(days => CAST(:window_days AS int)) AS w,
           CAST(:branch_code AS text) AS branch_code
),
t AS (
    SELECT tk.id, tk.branch_id, tk.created_at, tk.priority, tk.issue_tag, tk.sla_deadline,
           CASE WHEN tk.resolved_at < p.as_of THEN tk.resolved_at END AS resolved_at
    FROM tickets tk CROSS JOIN p
    WHERE tk.created_at < p.as_of
),
per AS (
    SELECT
        b.id AS branch_id, b.code AS branch_code, b.name AS branch_name, b.city,
        count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w)                                   AS current,
        count(t.id) FILTER (WHERE t.created_at >= p.as_of - 2 * p.w AND t.created_at < p.as_of - p.w) AS prior,
        count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w AND t.priority = 'Critical')       AS critical_current,
        count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w
                              AND t.resolved_at IS NOT NULL AND t.resolved_at <= t.sla_deadline)  AS sla_met,
        count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w
                              AND ((t.resolved_at IS NOT NULL AND t.resolved_at > t.sla_deadline)
                                   OR (t.resolved_at IS NULL AND t.sla_deadline < p.as_of)))       AS sla_breaches,
        count(t.id) FILTER (WHERE t.resolved_at IS NULL)                                            AS open_backlog,
        count(t.id) FILTER (WHERE t.resolved_at IS NULL AND t.sla_deadline < p.as_of)              AS open_breached
    FROM branches b
    CROSS JOIN p
    LEFT JOIN t ON t.branch_id = b.id
    WHERE b.is_active AND (p.branch_code IS NULL OR b.code = p.branch_code)
    GROUP BY b.id, b.code, b.name, b.city
)
SELECT
    per.branch_code, per.branch_name, per.city,
    per.current, per.prior,
    per.current - per.prior                                                     AS change,
    round((per.current - per.prior)::numeric / NULLIF(per.prior, 0) * 100, 1)  AS wow_change_pct,
    per.critical_current,
    per.sla_breaches,
    round(100.0 * per.sla_met / NULLIF(per.sla_met + per.sla_breaches, 0), 1)  AS sla_compliance_rate_pct,
    per.open_backlog,
    per.open_breached,
    top.issue_tag                                                               AS top_issue_tag,
    COALESCE(top.n, 0)                                                          AS top_issue_tag_count
FROM per
CROSS JOIN p
LEFT JOIN LATERAL (
    SELECT t.issue_tag, count(*) AS n
    FROM t
    WHERE t.branch_id = per.branch_id AND t.created_at >= p.as_of - p.w
    GROUP BY t.issue_tag
    ORDER BY count(*) DESC, t.issue_tag
    LIMIT 1
) top ON TRUE
ORDER BY per.current DESC, per.branch_code;
