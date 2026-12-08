-- Ticket volume per category (creation-based), current vs prior window. All 5 categories always returned.
-- Params: :as_of, :window_days, :branch_code
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, make_interval(days => CAST(:window_days AS int)) AS w,
           CAST(:branch_code AS text) AS branch_code
),
t AS (
    SELECT tk.id, tk.category, tk.created_at
    FROM tickets tk CROSS JOIN p LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE p.branch_code IS NULL OR b.code = p.branch_code
),
cats(category, ord) AS (
    VALUES ('Technical', 1), ('Billing', 2), ('Delivery/Logistics', 3), ('Operations', 4), ('General', 5)
),
c AS (
    SELECT cats.category, cats.ord,
           count(t.id) FILTER (WHERE t.created_at >= p.as_of - p.w     AND t.created_at < p.as_of)       AS current,
           count(t.id) FILTER (WHERE t.created_at >= p.as_of - 2 * p.w AND t.created_at < p.as_of - p.w) AS prior
    FROM cats CROSS JOIN p LEFT JOIN t ON t.category = cats.category
    GROUP BY cats.category, cats.ord
)
SELECT category,
       current,
       prior,
       current - prior                                                       AS change,
       round((current - prior)::numeric / NULLIF(prior, 0) * 100, 1)         AS wow_change_pct,
       round(100.0 * current / NULLIF(sum(current) OVER (), 0), 1)           AS share_pct
FROM c
ORDER BY current DESC, ord;
