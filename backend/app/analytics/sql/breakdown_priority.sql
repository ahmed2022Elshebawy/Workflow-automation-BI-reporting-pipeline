-- Ticket volume per priority (creation-based), current vs prior window, ordered by severity.
-- Params: :as_of, :window_days, :branch_code
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, make_interval(days => CAST(:window_days AS int)) AS w,
           CAST(:branch_code AS text) AS branch_code
),
t AS (
    SELECT tk.id, tk.priority, tk.created_at
    FROM tickets tk CROSS JOIN p LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE p.branch_code IS NULL OR b.code = p.branch_code
),
prios(priority, ord) AS (VALUES ('Critical', 1), ('High', 2), ('Medium', 3), ('Low', 4)),
c AS (
    SELECT prios.priority, prios.ord,
           count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w     AND t.created_at < p.as_of)       AS current,
           count(t.id) FILTER (WHERE t.created_at >= p.as_of - 2 * p.w AND t.created_at < p.as_of - p.w) AS prior
    FROM prios CROSS JOIN p LEFT JOIN t ON t.priority = prios.priority
    GROUP BY prios.priority, prios.ord
)
SELECT priority,
       current,
       prior,
       current - prior                                                       AS change,
       round((current - prior)::numeric / NULLIF(prior, 0) * 100, 1)         AS wow_change_pct,
       round(100.0 * current / NULLIF(sum(current) OVER (), 0), 1)           AS share_pct
FROM c
ORDER BY ord;
