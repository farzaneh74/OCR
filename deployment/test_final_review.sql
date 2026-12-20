-- ═══════════════════════════════════════════════════════════════════════════
-- Test data for «اسناد بازنگری نهایی»: drawings with several revisions each.
--
-- Run it (from the deployment/ folder on the server):
--   docker compose exec -T postgres psql -U admin -d naghshekhani -v ON_ERROR_STOP=1 < test_final_review.sql
-- (use your PG_USER / PG_DBNAME from .env if they are not admin / naghshekhani)
--
-- Safe to run again: it first removes what an earlier run of this file made.
-- Everything it makes sits under tree group 99 (drawing numbers 99-…), so it
-- never touches a real drawing. To remove it, run only the CLEAN-UP part below.
--
-- What it makes, and what the page should show:
--   99-01-01-M-T1-001        4 revisions: first issue, A, B, C   -> shown, C latest
--   99-01-01-M-T1-002-001    3 revisions: 0, 1, 2 (numeric)      -> shown, 2 latest
--   99-01-01-M-T1-002-002    2 revisions: A, B (another sheet)   -> shown, B latest
--   99-01-01-E-T2-010        5 revisions: A to E                 -> shown, E latest
--   99-01-01-E-T2-012        A needs review, B clean             -> shown, B latest
--   99-01-01-I-T3-020        1 revision: A                       -> shown, A only
--   99-01-01-E-T2-011        B (latest) needs review             -> NOT shown
--                                                                  (it is in نیازمند بررسی)
-- The sheets have no image, so the viewer on a drawing's page stays empty.
-- ═══════════════════════════════════════════════════════════════════════════

BEGIN;

-- ── CLEAN-UP: what an earlier run of this file made ────────────────────────
DELETE FROM revisions WHERE content_sha256 LIKE 'final-review-test-%';
DELETE FROM documents WHERE full_number LIKE '99-01-01-%';

-- ── The drawings ───────────────────────────────────────────────────────────
DO $$
DECLARE
  d        record;
  n        int;
  i        int;
  code     text;
  full_no     text;
  parts    text[];
  doc_id   int;
  rev_id   int;
  review   boolean;
  warn     jsonb;
BEGIN
  FOR d IN SELECT * FROM (VALUES
    -- number,              sheet,  title,                              revisions,               revisions that need review
    ('99-01-01-M-T1-001',   '',     'PUMP HOUSE GENERAL ARRANGEMENT',   ARRAY['', 'A', 'B', 'C'],  ARRAY[]::text[]),
    ('99-01-01-M-T1-002',   '001',  'COOLING WATER PIPING SHEET 1',     ARRAY['0', '1', '2'],      ARRAY[]::text[]),
    ('99-01-01-M-T1-002',   '002',  'COOLING WATER PIPING SHEET 2',     ARRAY['A', 'B'],           ARRAY[]::text[]),
    ('99-01-01-E-T2-010',   '',     'SINGLE LINE DIAGRAM MCC PANEL',    ARRAY['A', 'B', 'C', 'D', 'E'], ARRAY[]::text[]),
    ('99-01-01-E-T2-012',   '',     'CABLE ROUTING LAYOUT',             ARRAY['A', 'B'],           ARRAY['A']),
    ('99-01-01-I-T3-020',   '',     'INSTRUMENT LOOP DIAGRAM',          ARRAY['A'],                ARRAY[]::text[]),
    ('99-01-01-E-T2-011',   '',     'EARTHING LAYOUT',                  ARRAY['A', 'B'],           ARRAY['B'])
  ) AS t(num, sheet, title, codes, needs_review)
  LOOP
    full_no := d.num || CASE WHEN d.sheet <> '' THEN '-' || d.sheet ELSE '' END;
    parts := string_to_array(d.num, '-');
    n     := array_length(d.codes, 1);

    INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number,
        tree_group, tree_unit, tree_section, tree_dept, tree_subdept, tree_serial,
        description, contractor, size, scale, item_numbers,
        latest_revision_code, revision_count, reference_count, created_at, updated_at)
    VALUES (gen_random_uuid()::text, full_no, d.num, d.sheet,
        parts[1], parts[2], parts[3], parts[4], parts[5], parts[6],
        d.title, 'italimpianti', 'A1', '1:50', '[]'::jsonb,
        '', 0, 0, now() - make_interval(days => 30 * n), now())
    RETURNING id INTO doc_id;

    FOR i IN 1..n LOOP
      code   := d.codes[i];
      review := code = ANY(d.needs_review);
      warn   := CASE WHEN review THEN jsonb_build_array(jsonb_build_object(
                  'id', 'test-' || i, 'code', 'key_field_missing', 'severity', 'warning',
                  'message', 'test: the revision box could not be read',
                  'params', jsonb_build_object('fields', jsonb_build_array('revision')),
                  'status', 'open'))
                ELSE '[]'::jsonb END;

      INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, is_latest,
          source_filename, source_format, content_sha256, file_size, status,
          warnings, open_warning_count, warning_category, processing_attempts, is_edited,
          title_block, title_block_raw, text_structured, text_structured_raw,
          created_at, updated_at, processed_at)
      VALUES (gen_random_uuid()::text, doc_id, code,
          -- the system's own ranking: "" < 0 < 1 < … < A < B < …
          CASE WHEN code = '' THEN -1
               WHEN code ~ '^[0-9]+$' THEN code::int
               ELSE 100 + (ascii(code) - 65) * 11 END,
          i = n,
          'FSS' || replace(d.num, '-', '') || d.sheet
              || CASE WHEN code <> '' THEN '-' || code ELSE '' END || '.tif',
          'image', 'final-review-test-' || full_no || '-' || i, 1000, 'ready',
          warn, CASE WHEN review THEN 1 ELSE 0 END,
          CASE WHEN review THEN 'needs_review' END, 1, false,
          jsonb_build_object('drawing_number', d.num, 'drawing_number_core', d.num,
                             'sheet_number', d.sheet, 'revision', code,
                             'description', d.title, 'contractor', 'italimpianti',
                             'size', 'A1', 'scale', '1:50', 'issue', 'AS BUILT',
                             'item_number', '[]'::jsonb),
          jsonb_build_object('drawing_number', d.num, 'sheet_number', d.sheet,
                             'revision', code, 'description', d.title),
          jsonb_build_object('bill_of_material', '[]'::jsonb, 'revision_list', '[]'::jsonb,
                             'reference_dwg', '[]'::jsonb, 'other_texts', '[]'::jsonb),
          jsonb_build_object('bill_of_material', '[]'::jsonb, 'revision_list', '[]'::jsonb,
                             'reference_dwg', '[]'::jsonb, 'other_texts', '[]'::jsonb),
          now() - make_interval(days => 30 * (n - i)),
          now() - make_interval(days => 30 * (n - i)),
          now() - make_interval(days => 30 * (n - i)))
      RETURNING id INTO rev_id;
    END LOOP;

    -- The newest revision is the document's latest, as the pipeline would record it.
    UPDATE documents
       SET latest_revision_id = rev_id,
           latest_revision_code = d.codes[n],
           revision_count = n
     WHERE id = doc_id;
  END LOOP;
END $$;

COMMIT;

-- What was made: one line per drawing, and whether the page should show it.
SELECT d.full_number, d.revision_count AS revisions, d.latest_revision_code AS latest,
       CASE WHEN r.warning_category = 'needs_review' THEN 'no (needs review)' ELSE 'yes' END
         AS on_final_review_page
  FROM documents d JOIN revisions r ON r.id = d.latest_revision_id
 WHERE d.full_number LIKE '99-01-01-%'
 ORDER BY d.full_number;
