-- Live SLA risk on the open backlog at :as_of (tickets created before as_of and not resolved by then).
-- Params: :as_of, :branch_code
WITH p AS (
    SELECT CAST(:as_of AS timestamptz) AS as_of, CAST(:branch_code AS text) AS branch_code
),
open_t AS (
    SELECT tk.*
    FROM tickets tk CROSS JOIN p LEFT JOIN branches b ON b.id = tk.branch_id
    WHERE tk.created_at < p.as_of
      AND (tk.resolved_at IS NULL OR tk.resolved_at >= p.as_of)
      AND (p.branch_code IS NULL OR b.code = p.branch_code)
)
SELECT
    count(*)                                                                               AS open_tickets,
    count(*) FILTER (WHERE o.sla_deadline < p.as_of)                                       AS open_breached,
    count(*) FILTER (WHERE o.sla_deadline >= p.as_of
                       AND o.sla_deadline < p.as_of + interval '4 hours')                  AS due_next_4h,
    count(*) FILTER (WHERE o.priority = 'Critical')                                        AS open_critical,
    count(*) FILTER (WHERE o.priority = 'Critical' AND o.sla_deadline < p.as_of)           AS open_critical_breached,
    count(*) FILTER (WHERE o.requires_human_review)                                        AS open_needing_review,
    round(COALESCE(max(EXTRACT(EPOCH FROM (p.as_of - o.created_at)) / 3600.0), 0)::numeric, 1) AS oldest_open_hours
FROM p LEFT JOIN open_t o ON TRUE;
