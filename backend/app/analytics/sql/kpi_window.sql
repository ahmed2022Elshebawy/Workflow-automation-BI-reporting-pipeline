-- ════════════════════════════════════════════════════════════════════════════
-- KPI comparison: current window vs prior window, all arithmetic in SQL.
--   current = [as_of - w, as_of)      prior = [as_of - 2w, as_of - w)
-- Params: :as_of timestamptz, :window_days int, :branch_code text|null
-- Output: one row per metric with current, prior, wow_change_pct, wow_change_pp,
--         direction (up/down/flat) and assessment (improved/worsened/unchanged).
-- Facts after :as_of are ignored, so historical as_of values are reproducible.
-- ════════════════════════════════════════════════════════════════════════════
WITH p AS (
    SELECT CAST(:as_of AS timestamptz)                     AS as_of,
           make_interval(days => CAST(:window_days AS int)) AS w,
           CAST(:branch_code AS text)                      AS branch_code
),
t AS (
    SELECT tk.id, tk.created_at, tk.priority, tk.sla_deadline, tk.resolution_hours,
           -- resolution as known at as_of (a later resolution does not exist yet)
           CASE WHEN tk.resolved_at < p.as_of THEN tk.resolved_at END AS resolved_at
    FROM tickets tk
    CROSS JOIN p
    LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE tk.created_at < p.as_of
      AND (p.branch_code IS NULL OR b.code = p.branch_code)
),
win AS (
    SELECT 'current'::text AS period, p.as_of - p.w AS w_start, p.as_of AS w_end, p.as_of FROM p
    UNION ALL
    SELECT 'prior', p.as_of - 2 * p.w, p.as_of - p.w, p.as_of FROM p
),
per AS (
    SELECT
        win.period,
        count(t.id) FILTER (WHERE t.created_at >= win.w_start AND t.created_at < win.w_end)        AS total_tickets,
        count(t.id) FILTER (WHERE t.resolved_at >= win.w_start AND t.resolved_at < win.w_end)      AS resolved_tickets,
        round(avg(t.resolution_hours)
              FILTER (WHERE t.resolved_at >= win.w_start AND t.resolved_at < win.w_end), 1)       AS avg_resolution_hours,
        count(t.id) FILTER (WHERE t.created_at >= win.w_start AND t.created_at < win.w_end
                              AND t.priority = 'Critical')                                         AS critical_tickets,
        -- SLA outcome of the window's creation cohort, judged with everything known at as_of
        count(t.id) FILTER (WHERE t.created_at >= win.w_start AND t.created_at < win.w_end
                              AND t.resolved_at IS NOT NULL AND t.resolved_at <= t.sla_deadline)   AS sla_met,
        count(t.id) FILTER (WHERE t.created_at >= win.w_start AND t.created_at < win.w_end
                              AND ((t.resolved_at IS NOT NULL AND t.resolved_at > t.sla_deadline)
                                   OR (t.resolved_at IS NULL AND t.sla_deadline < win.as_of)))     AS sla_breaches,
        -- point-in-time backlog at the END of the window (as_of for current, as_of - w for prior)
        count(t.id) FILTER (WHERE t.created_at < win.w_end
                              AND (t.resolved_at IS NULL OR t.resolved_at >= win.w_end))           AS open_backlog
    FROM win
    LEFT JOIN t ON TRUE
    GROUP BY win.period
),
m AS (
    SELECT x.*
    FROM (SELECT * FROM per WHERE period = 'current') c,
         (SELECT * FROM per WHERE period = 'prior')   pr,
    LATERAL (VALUES
        (1, 'total_tickets',           false, 'down', c.total_tickets::numeric,    pr.total_tickets::numeric),
        (2, 'open_backlog',            false, 'down', c.open_backlog::numeric,     pr.open_backlog::numeric),
        (3, 'resolved_tickets',        false, 'up',   c.resolved_tickets::numeric, pr.resolved_tickets::numeric),
        (4, 'avg_resolution_hours',    false, 'down', c.avg_resolution_hours,      pr.avg_resolution_hours),
        (5, 'sla_compliance_rate_pct', true,  'up',
             round(100.0 * c.sla_met  / NULLIF(c.sla_met  + c.sla_breaches, 0), 1),
             round(100.0 * pr.sla_met / NULLIF(pr.sla_met + pr.sla_breaches, 0), 1)),
        (6, 'sla_breaches',            false, 'down', c.sla_breaches::numeric,     pr.sla_breaches::numeric),
        (7, 'critical_tickets',        false, 'down', c.critical_tickets::numeric, pr.critical_tickets::numeric)
    ) AS x(ord, metric, is_rate, better_when, cur_v, pri_v)
)
SELECT
    metric,
    cur_v                                                       AS current,
    pri_v                                                       AS prior,
    round((cur_v - pri_v) / NULLIF(pri_v, 0) * 100, 1)          AS wow_change_pct,
    CASE WHEN is_rate THEN round(cur_v - pri_v, 1) END          AS wow_change_pp,
    CASE WHEN cur_v IS NULL OR pri_v IS NULL THEN NULL
         WHEN cur_v > pri_v THEN 'up' WHEN cur_v < pri_v THEN 'down' ELSE 'flat' END AS direction,
    better_when,
    CASE WHEN cur_v IS NULL OR pri_v IS NULL THEN NULL
         WHEN cur_v = pri_v THEN 'unchanged'
         WHEN (cur_v < pri_v) = (better_when = 'down') THEN 'improved'
         ELSE 'worsened' END                                     AS assessment
FROM m
ORDER BY ord;
