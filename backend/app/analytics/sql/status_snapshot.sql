-- Lifetime ticket count by CURRENT status (status history is not reconstructed), plus point-in-time
-- open vs resolved for tickets created before :as_of. Params: :as_of, :branch_code
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, CAST(:branch_code AS text) AS branch_code
),
t AS (
    SELECT tk.status, tk.created_at, tk.resolved_at
    FROM tickets tk CROSS JOIN p LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE tk.created_at < p.as_of AND (p.branch_code IS NULL OR b.code = p.branch_code)
)
SELECT
    count(*) FILTER (WHERE t.status = 'open')                                   AS open,
    count(*) FILTER (WHERE t.status = 'in_progress')                            AS in_progress,
    count(*) FILTER (WHERE t.status = 'resolved')                               AS resolved,
    count(*) FILTER (WHERE t.status = 'closed')                                 AS closed,
    count(*)                                                                    AS total,
    count(*) FILTER (WHERE t.resolved_at IS NULL OR t.resolved_at >= p.as_of)   AS unresolved_at_as_of,
    count(*) FILTER (WHERE t.resolved_at < p.as_of)                             AS resolved_by_as_of
FROM p LEFT JOIN t ON TRUE;
