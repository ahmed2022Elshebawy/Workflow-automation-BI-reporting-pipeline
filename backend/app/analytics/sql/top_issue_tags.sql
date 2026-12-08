-- Top recurring issue themes (issue_tag): current vs prior counts, the branches most affected in the
-- current window, and the most recent sample summaries (English + Arabic localized).
-- Ordered by current volume, then by growth. Params: :as_of, :window_days, :branch_code, :limit
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, make_interval(days => CAST(:window_days AS int)) AS w,
           CAST(:branch_code AS text) AS branch_code
),
t AS (
    SELECT tk.*, b.code AS branch_code_
    FROM tickets tk CROSS JOIN p LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE p.branch_code IS NULL OR b.code = p.branch_code
),
cur AS (SELECT t.* FROM t, p WHERE t.created_at >= p.as_of - p.w AND t.created_at < p.as_of),
pri AS (SELECT t.* FROM t, p WHERE t.created_at >= p.as_of - 2 * p.w AND t.created_at < p.as_of - p.w),
tags AS (
    SELECT issue_tag,
           count(*) FILTER (WHERE period = 'current')       AS current,
           count(*) FILTER (WHERE period = 'prior')         AS prior,
           mode() WITHIN GROUP (ORDER BY category)          AS category
    FROM (SELECT issue_tag, category, 'current' AS period FROM cur
          UNION ALL
          SELECT issue_tag, category, 'prior' FROM pri) u
    GROUP BY issue_tag
),
branch_counts AS (
    SELECT issue_tag, COALESCE(branch_code_, 'UNASSIGNED') AS branch_code, count(*) AS n,
           row_number() OVER (PARTITION BY issue_tag ORDER BY count(*) DESC, COALESCE(branch_code_, 'UNASSIGNED')) AS rn
    FROM cur
    GROUP BY issue_tag, COALESCE(branch_code_, 'UNASSIGNED')
),
samples_en AS (
    SELECT issue_tag, short_summary_en AS s,
           row_number() OVER (PARTITION BY issue_tag ORDER BY created_at DESC, id) AS rn
    FROM cur
),
samples_ar AS (
    SELECT issue_tag, short_summary_localized AS s,
           row_number() OVER (PARTITION BY issue_tag ORDER BY created_at DESC, id) AS rn
    FROM cur WHERE language = 'ar'
),
total AS (SELECT count(*) AS n FROM cur)
SELECT
    tg.issue_tag,
    tg.category,
    tg.current,
    tg.prior,
    tg.current - tg.prior                                                     AS change,
    round((tg.current - tg.prior)::numeric / NULLIF(tg.prior, 0) * 100, 1)    AS wow_change_pct,
    round(100.0 * tg.current / NULLIF(total.n, 0), 1)                         AS share_pct,
    COALESCE((SELECT json_agg(json_build_object('branch_code', bc.branch_code, 'count', bc.n) ORDER BY bc.rn)
              FROM branch_counts bc WHERE bc.issue_tag = tg.issue_tag AND bc.rn <= 3), '[]'::json)  AS top_branches,
    COALESCE((SELECT json_agg(se.s ORDER BY se.rn)
              FROM samples_en se WHERE se.issue_tag = tg.issue_tag AND se.rn <= 2), '[]'::json)     AS sample_summaries,
    COALESCE((SELECT json_agg(sa.s ORDER BY sa.rn)
              FROM samples_ar sa WHERE sa.issue_tag = tg.issue_tag AND sa.rn <= 2), '[]'::json)     AS sample_summaries_localized
FROM tags tg CROSS JOIN total
ORDER BY tg.current DESC, tg.current - tg.prior DESC, tg.issue_tag
LIMIT CAST(:limit AS int);
