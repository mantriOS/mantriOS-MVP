-- ==============================================================================
-- Migration: High-Scale Query Performance Indexes & Server-Side RPCs
-- Run this in your Supabase SQL Editor (Dashboard -> SQL Editor -> New Query)
--
-- Techniques applied:
--   1. B-Tree composite & partial indexes for O(log N) filtering and top-K urgent
--   2. Foreign-key index on analysis(petition_id, id DESC) for LATERAL joins
--   3. pg_trgm GIN indexes for fast substring ILIKE search
--   4. Single-round-trip Postgres RPCs for pagination, dashboard, and analytics
--      (pushes COUNT/GROUP BY/LIMIT/JOIN into Postgres; transfers minimal JSON)
-- ==============================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ── 1. Indexes on petitions ───────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_petitions_status_lower_id_desc
    ON public.petitions (lower(status), id DESC);

CREATE INDEX IF NOT EXISTS idx_petitions_open_id_desc
    ON public.petitions (id DESC)
    WHERE lower(status) NOT IN ('resolved', 'rejected');

CREATE INDEX IF NOT EXISTS idx_petitions_subject_trgm
    ON public.petitions USING gin (subject gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_petitions_body_trgm
    ON public.petitions USING gin (body gin_trgm_ops);

-- ── 2. Indexes on analysis ────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_analysis_petition_id_id_desc
    ON public.analysis (petition_id, id DESC);

CREATE INDEX IF NOT EXISTS idx_analysis_priority_lower_petition_id
    ON public.analysis (lower(priority), petition_id DESC);

CREATE INDEX IF NOT EXISTS idx_analysis_dept_lower_petition_id
    ON public.analysis (lower(department_code), petition_id DESC);

CREATE INDEX IF NOT EXISTS idx_analysis_high_priority_petition_id
    ON public.analysis (petition_id DESC)
    WHERE upper(priority) = 'HIGH';

CREATE INDEX IF NOT EXISTS idx_analysis_summary_trgm
    ON public.analysis USING gin (summary gin_trgm_ops);

-- ── 3. Indexes on petition_documents ──────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_petition_documents_petition_id_id
    ON public.petition_documents (petition_id, id ASC);


-- ── 4. RPC: Paginated & Filtered Petitions ────────────────────────────────────
CREATE OR REPLACE FUNCTION public.list_petitions_page(
    p_page integer DEFAULT 1,
    p_page_size integer DEFAULT 20,
    p_status text DEFAULT NULL,
    p_priority text DEFAULT NULL,
    p_department text DEFAULT NULL,
    p_search text DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = public, extensions
AS $$
DECLARE
    v_limit integer := LEAST(GREATEST(COALESCE(p_page_size, 20), 1), 100);
    v_offset integer := GREATEST(COALESCE(p_page, 1) - 1, 0) * v_limit;
    v_status text := NULLIF(btrim(p_status), '');
    v_priority text := NULLIF(btrim(p_priority), '');
    v_department text := NULLIF(btrim(p_department), '');
    v_search text := NULLIF(btrim(p_search), '');
    v_search_pattern text;
    v_total bigint;
    v_items jsonb;
BEGIN
    -- Fast path 1: No analysis/search filters.
    -- Paginate and count directly on petitions, then laterally join ONLY <= v_limit rows.
    IF v_priority IS NULL AND v_department IS NULL AND v_search IS NULL THEN
        SELECT COUNT(*)
        INTO v_total
        FROM public.petitions p
        WHERE v_status IS NULL OR lower(p.status) = lower(v_status);

        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object(
                    'id', page_rows.id,
                    'subject', page_rows.subject,
                    'body', page_rows.body,
                    'status', page_rows.status,
                    'analysis', CASE
                        WHEN a.id IS NULL THEN NULL
                        ELSE jsonb_build_object(
                            'summary', a.summary,
                            'department_code', a.department_code,
                            'priority', a.priority,
                            'confidence', a.confidence::float8,
                            'reason', a.reason
                        )
                    END
                )
                ORDER BY page_rows.id DESC
            ),
            '[]'::jsonb
        )
        INTO v_items
        FROM (
            SELECT p.id, p.subject, p.body, p.status
            FROM public.petitions p
            WHERE v_status IS NULL OR lower(p.status) = lower(v_status)
            ORDER BY p.id DESC
            LIMIT v_limit OFFSET v_offset
        ) page_rows
        LEFT JOIN LATERAL (
            SELECT a.id, a.summary, a.department_code, a.priority, a.confidence, a.reason
            FROM public.analysis a
            WHERE a.petition_id = page_rows.id
            ORDER BY a.id DESC
            LIMIT 1
        ) a ON true;

        RETURN jsonb_build_object('items', v_items, 'total', COALESCE(v_total, 0));
    END IF;

    -- Fast path 2: Priority / Department filter without text search.
    -- Drives from indexed analysis columns ordered by petition_id DESC.
    IF v_search IS NULL THEN
        WITH matched AS (
            SELECT
                p.id,
                p.subject,
                p.body,
                p.status,
                a.summary,
                a.department_code,
                a.priority,
                a.confidence,
                a.reason
            FROM public.analysis a
            JOIN public.petitions p ON p.id = a.petition_id
            WHERE NOT EXISTS (
                SELECT 1
                FROM public.analysis a2
                WHERE a2.petition_id = a.petition_id
                  AND a2.id > a.id
            )
              AND (v_priority IS NULL OR lower(a.priority) = lower(v_priority))
              AND (v_department IS NULL OR lower(a.department_code) = lower(v_department))
              AND (v_status IS NULL OR lower(p.status) = lower(v_status))
        ),
        counted AS (
            SELECT COUNT(*) AS total FROM matched
        ),
        paged AS (
            SELECT *
            FROM matched
            ORDER BY id DESC
            LIMIT v_limit OFFSET v_offset
        )
        SELECT
            (SELECT total FROM counted),
            COALESCE(
                (
                    SELECT jsonb_agg(
                        jsonb_build_object(
                            'id', paged.id,
                            'subject', paged.subject,
                            'body', paged.body,
                            'status', paged.status,
                            'analysis', jsonb_build_object(
                                'summary', paged.summary,
                                'department_code', paged.department_code,
                                'priority', paged.priority,
                                'confidence', paged.confidence::float8,
                                'reason', paged.reason
                            )
                        )
                        ORDER BY paged.id DESC
                    )
                    FROM paged
                ),
                '[]'::jsonb
            )
        INTO v_total, v_items;

        RETURN jsonb_build_object('items', v_items, 'total', COALESCE(v_total, 0));
    END IF;

    -- Path 3: Substring search (accelerated by pg_trgm GIN indexes).
    v_search_pattern := '%' || replace(replace(replace(v_search, '\', '\\'), '%', '\%'), '_', '\_') || '%';

    WITH filtered AS (
        SELECT
            p.id,
            p.subject,
            p.body,
            p.status,
            a.id AS analysis_id,
            a.summary,
            a.department_code,
            a.priority,
            a.confidence,
            a.reason
        FROM public.petitions p
        LEFT JOIN LATERAL (
            SELECT a.id, a.summary, a.department_code, a.priority, a.confidence, a.reason
            FROM public.analysis a
            WHERE a.petition_id = p.id
            ORDER BY a.id DESC
            LIMIT 1
        ) a ON true
        WHERE (v_status IS NULL OR lower(p.status) = lower(v_status))
          AND (v_priority IS NULL OR (a.id IS NOT NULL AND lower(a.priority) = lower(v_priority)))
          AND (v_department IS NULL OR (a.id IS NOT NULL AND lower(a.department_code) = lower(v_department)))
          AND (
              p.id::text ILIKE v_search_pattern ESCAPE '\'
              OR p.subject ILIKE v_search_pattern ESCAPE '\'
              OR p.body ILIKE v_search_pattern ESCAPE '\'
              OR p.status ILIKE v_search_pattern ESCAPE '\'
              OR (a.id IS NOT NULL AND a.department_code ILIKE v_search_pattern ESCAPE '\')
              OR (a.id IS NOT NULL AND a.summary ILIKE v_search_pattern ESCAPE '\')
          )
    ),
    counted AS (
        SELECT COUNT(*) AS total FROM filtered
    ),
    paged AS (
        SELECT *
        FROM filtered
        ORDER BY id DESC
        LIMIT v_limit OFFSET v_offset
    )
    SELECT
        (SELECT total FROM counted),
        COALESCE(
            (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'id', paged.id,
                        'subject', paged.subject,
                        'body', paged.body,
                        'status', paged.status,
                        'analysis', CASE
                            WHEN paged.analysis_id IS NULL THEN NULL
                            ELSE jsonb_build_object(
                                'summary', paged.summary,
                                'department_code', paged.department_code,
                                'priority', paged.priority,
                                'confidence', paged.confidence::float8,
                                'reason', paged.reason
                            )
                        END
                    )
                    ORDER BY paged.id DESC
                )
                FROM paged
            ),
            '[]'::jsonb
        )
    INTO v_total, v_items;

    RETURN jsonb_build_object('items', v_items, 'total', COALESCE(v_total, 0));
END;
$$;


-- ── 5. RPC: Dashboard Stats (Single Round-Trip) ───────────────────────────────
CREATE OR REPLACE FUNCTION public.get_dashboard_stats()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public, extensions
AS $$
    WITH petition_counts AS (
        SELECT
            COUNT(*) AS total,
            COUNT(*) FILTER (WHERE lower(status) = 'pending') AS pending,
            COUNT(*) FILTER (WHERE lower(status) = 'forwarded') AS forwarded
        FROM public.petitions
    ),
    latest_analysis AS (
        SELECT DISTINCT ON (a.petition_id)
            a.petition_id,
            a.department_code,
            a.priority
        FROM public.analysis a
        ORDER BY a.petition_id, a.id DESC
    ),
    analysis_counts AS (
        SELECT
            COUNT(*) AS analysed,
            COUNT(*) FILTER (WHERE upper(priority) = 'HIGH') AS high_priority
        FROM latest_analysis
    ),
    dept_counts AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object('value', department_code, 'count', cnt)
                ORDER BY cnt DESC, department_code ASC
            ),
            '[]'::jsonb
        ) AS by_department
        FROM (
            SELECT department_code, COUNT(*) AS cnt
            FROM latest_analysis
            WHERE department_code IS NOT NULL AND department_code <> ''
            GROUP BY department_code
        ) d
    ),
    recent_rows AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object(
                    'id', p.id,
                    'subject', p.subject,
                    'body', p.body,
                    'status', p.status,
                    'analysis', CASE
                        WHEN a.id IS NULL THEN NULL
                        ELSE jsonb_build_object(
                            'summary', a.summary,
                            'department_code', a.department_code,
                            'priority', a.priority,
                            'confidence', a.confidence::float8,
                            'reason', a.reason
                        )
                    END
                )
                ORDER BY p.id DESC
            ),
            '[]'::jsonb
        ) AS recent
        FROM (
            SELECT id, subject, body, status
            FROM public.petitions
            ORDER BY id DESC
            LIMIT 6
        ) p
        LEFT JOIN LATERAL (
            SELECT a.id, a.summary, a.department_code, a.priority, a.confidence, a.reason
            FROM public.analysis a
            WHERE a.petition_id = p.id
            ORDER BY a.id DESC
            LIMIT 1
        ) a ON true
    ),
    urgent_rows AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object(
                    'id', u.id,
                    'subject', u.subject,
                    'body', u.body,
                    'status', u.status,
                    'analysis', jsonb_build_object(
                        'summary', u.summary,
                        'department_code', u.department_code,
                        'priority', u.priority,
                        'confidence', u.confidence::float8,
                        'reason', u.reason
                    )
                )
                ORDER BY u.id DESC
            ),
            '[]'::jsonb
        ) AS urgent
        FROM (
            SELECT
                p.id,
                p.subject,
                p.body,
                p.status,
                a.summary,
                a.department_code,
                a.priority,
                a.confidence,
                a.reason
            FROM public.analysis a
            JOIN public.petitions p ON p.id = a.petition_id
            WHERE upper(a.priority) = 'HIGH'
              AND NOT EXISTS (
                  SELECT 1
                  FROM public.analysis a2
                  WHERE a2.petition_id = a.petition_id
                    AND a2.id > a.id
              )
              AND lower(p.status) NOT IN ('resolved', 'rejected')
            ORDER BY p.id DESC
            LIMIT 4
        ) u
    )
    SELECT jsonb_build_object(
        'total', pc.total,
        'pending', pc.pending,
        'analysed', ac.analysed,
        'high_priority', ac.high_priority,
        'forwarded', pc.forwarded,
        'recent', rr.recent,
        'urgent', ur.urgent,
        'by_department', dc.by_department
    )
    FROM petition_counts pc, analysis_counts ac, dept_counts dc, recent_rows rr, urgent_rows ur;
$$;


-- ── 6. RPC: Analytics Stats (Single Round-Trip) ───────────────────────────────
CREATE OR REPLACE FUNCTION public.get_analytics_stats()
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public, extensions
AS $$
    WITH petition_counts AS (
        SELECT
            COUNT(*) AS total,
            COUNT(*) FILTER (WHERE lower(status) = 'resolved') AS resolved,
            COUNT(*) FILTER (WHERE lower(status) = 'rejected') AS rejected
        FROM public.petitions
    ),
    latest_analysis AS (
        SELECT DISTINCT ON (a.petition_id)
            a.petition_id,
            a.department_code,
            a.priority
        FROM public.analysis a
        ORDER BY a.petition_id, a.id DESC
    ),
    dept_counts AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object('value', department_code, 'count', cnt)
                ORDER BY cnt DESC, department_code ASC
            ),
            '[]'::jsonb
        ) AS by_department
        FROM (
            SELECT department_code, COUNT(*) AS cnt
            FROM latest_analysis
            WHERE department_code IS NOT NULL AND department_code <> ''
            GROUP BY department_code
        ) d
    ),
    priority_counts AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object('value', priority, 'count', cnt)
                ORDER BY cnt DESC, priority ASC
            ),
            '[]'::jsonb
        ) AS by_priority
        FROM (
            SELECT priority, COUNT(*) AS cnt
            FROM latest_analysis
            WHERE priority IS NOT NULL AND priority <> ''
            GROUP BY priority
        ) pr
    ),
    status_counts AS (
        SELECT COALESCE(
            jsonb_agg(
                jsonb_build_object('value', status, 'count', cnt)
                ORDER BY cnt DESC, status ASC
            ),
            '[]'::jsonb
        ) AS by_status
        FROM (
            SELECT status, COUNT(*) AS cnt
            FROM public.petitions
            WHERE status IS NOT NULL AND status <> ''
            GROUP BY status
        ) s
    )
    SELECT jsonb_build_object(
        'total', pc.total,
        'resolved', pc.resolved,
        'rejected', pc.rejected,
        'open', pc.total - pc.resolved - pc.rejected,
        'resolution_rate', CASE
            WHEN pc.total > 0 THEN ROUND((pc.resolved::numeric / pc.total::numeric) * 100)::int
            ELSE 0
        END,
        'by_department', dc.by_department,
        'by_priority', prc.by_priority,
        'by_status', sc.by_status
    )
    FROM petition_counts pc, dept_counts dc, priority_counts prc, status_counts sc;
$$;


-- ── 7. Restrict RPC Execution to Backend service_role Only ────────────────────
REVOKE ALL ON FUNCTION public.list_petitions_page(integer, integer, text, text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.list_petitions_page(integer, integer, text, text, text, text) TO service_role;

REVOKE ALL ON FUNCTION public.get_dashboard_stats() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_dashboard_stats() TO service_role;

REVOKE ALL ON FUNCTION public.get_analytics_stats() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_analytics_stats() TO service_role;
