-- ═══════════════════════════════════════════════════════════════════════════
-- Test data for «اسناد بازنگری نهایی»: drawings with several revisions each.
-- SQL Server (T-SQL).
--
-- Run it (from the deployment/ folder on the server; the password is
-- MSSQL_SA_PASSWORD from .env):
--   docker compose exec -T sqlserver /opt/mssql-tools18/bin/sqlcmd -C -b -f 65001 \
--       -U sa -P '<password>' -d naghshekhani < test_final_review.sql
-- (use your MSSQL_DATABASE from .env if it is not naghshekhani)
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
SET NOCOUNT ON;
SET XACT_ABORT ON;
BEGIN TRANSACTION;

-- ── CLEAN-UP: what an earlier run of this file made ────────────────────────
DELETE FROM revisions WHERE content_sha256 LIKE N'final-review-test-%';
DELETE FROM documents WHERE full_number LIKE N'99-01-01-%';

DECLARE @now DATETIME2(6) = SYSUTCDATETIME();

-- ── The drawings ───────────────────────────────────────────────────────────
CREATE TABLE #drawings (num NVARCHAR(32), sheet NVARCHAR(8), title NVARCHAR(128), n INT);
INSERT INTO #drawings VALUES
  (N'99-01-01-M-T1-001', N'',    N'PUMP HOUSE GENERAL ARRANGEMENT', 4),
  (N'99-01-01-M-T1-002', N'001', N'COOLING WATER PIPING SHEET 1',   3),
  (N'99-01-01-M-T1-002', N'002', N'COOLING WATER PIPING SHEET 2',   2),
  (N'99-01-01-E-T2-010', N'',    N'SINGLE LINE DIAGRAM MCC PANEL',  5),
  (N'99-01-01-E-T2-012', N'',    N'CABLE ROUTING LAYOUT',           2),
  (N'99-01-01-I-T3-020', N'',    N'INSTRUMENT LOOP DIAGRAM',        1),
  (N'99-01-01-E-T2-011', N'',    N'EARTHING LAYOUT',                2);

-- Each drawing's revisions, oldest first; `review` marks one that needs review.
CREATE TABLE #revisions (num NVARCHAR(32), sheet NVARCHAR(8), pos INT, code NVARCHAR(4), review BIT);
INSERT INTO #revisions VALUES
  (N'99-01-01-M-T1-001', N'',    1, N'',  0), (N'99-01-01-M-T1-001', N'',    2, N'A', 0),
  (N'99-01-01-M-T1-001', N'',    3, N'B', 0), (N'99-01-01-M-T1-001', N'',    4, N'C', 0),
  (N'99-01-01-M-T1-002', N'001', 1, N'0', 0), (N'99-01-01-M-T1-002', N'001', 2, N'1', 0),
  (N'99-01-01-M-T1-002', N'001', 3, N'2', 0),
  (N'99-01-01-M-T1-002', N'002', 1, N'A', 0), (N'99-01-01-M-T1-002', N'002', 2, N'B', 0),
  (N'99-01-01-E-T2-010', N'',    1, N'A', 0), (N'99-01-01-E-T2-010', N'',    2, N'B', 0),
  (N'99-01-01-E-T2-010', N'',    3, N'C', 0), (N'99-01-01-E-T2-010', N'',    4, N'D', 0),
  (N'99-01-01-E-T2-010', N'',    5, N'E', 0),
  (N'99-01-01-E-T2-012', N'',    1, N'A', 1), (N'99-01-01-E-T2-012', N'',    2, N'B', 0),
  (N'99-01-01-I-T3-020', N'',    1, N'A', 0),
  (N'99-01-01-E-T2-011', N'',    1, N'A', 0), (N'99-01-01-E-T2-011', N'',    2, N'B', 1);

-- A drawing's full number, and the parts of its tree path (34-04-01-M-U4-501).
INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number,
    tree_group, tree_unit, tree_section, tree_dept, tree_subdept, tree_serial,
    description, contractor, size, scale, item_numbers,
    latest_revision_code, revision_count, reference_count, created_at, updated_at)
SELECT LOWER(CONVERT(NVARCHAR(36), NEWID())),
       d.num + CASE WHEN d.sheet <> N'' THEN N'-' + d.sheet ELSE N'' END, d.num, d.sheet,
       PARSENAME(REPLACE(LEFT(d.num, 8), N'-', N'.'), 3),        -- 99
       PARSENAME(REPLACE(LEFT(d.num, 8), N'-', N'.'), 2),        -- 01
       PARSENAME(REPLACE(LEFT(d.num, 8), N'-', N'.'), 1),        -- 01
       PARSENAME(REPLACE(SUBSTRING(d.num, 10, 32), N'-', N'.'), 3),  -- M
       PARSENAME(REPLACE(SUBSTRING(d.num, 10, 32), N'-', N'.'), 2),  -- T1
       PARSENAME(REPLACE(SUBSTRING(d.num, 10, 32), N'-', N'.'), 1),  -- 001
       d.title, N'italimpianti', N'A1', N'1:50', N'[]',
       N'', 0, 0, DATEADD(day, -30 * d.n, @now), @now
  FROM #drawings d;

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, is_latest,
    source_filename, source_format, content_sha256, file_size, status,
    warnings, open_warning_count, warning_category, processing_attempts, is_edited,
    title_block, title_block_raw, text_structured, text_structured_raw,
    created_at, updated_at, processed_at)
SELECT LOWER(CONVERT(NVARCHAR(36), NEWID())), doc.id, r.code,
       -- the system's own ranking: "" < 0 < 1 < … < A < B < …
       CASE WHEN r.code = N'' THEN -1
            WHEN TRY_CAST(r.code AS INT) IS NOT NULL THEN TRY_CAST(r.code AS INT)
            ELSE 100 + (ASCII(r.code) - 65) * 11 END,
       CASE WHEN r.pos = d.n THEN 1 ELSE 0 END,
       N'FSS' + REPLACE(r.num, N'-', N'') + r.sheet
           + CASE WHEN r.code <> N'' THEN N'-' + r.code ELSE N'' END + N'.tif',
       N'image', N'final-review-test-' + doc.full_number + N'-' + CAST(r.pos AS NVARCHAR(4)),
       1000, N'ready',
       CASE WHEN r.review = 1
            THEN N'[{"id":"test-' + CAST(r.pos AS NVARCHAR(4)) + N'","code":"key_field_missing",'
                 + N'"severity":"warning","message":"test: the revision box could not be read",'
                 + N'"params":{"fields":["revision"]},"status":"open"}]'
            ELSE N'[]' END,
       CASE WHEN r.review = 1 THEN 1 ELSE 0 END,
       CASE WHEN r.review = 1 THEN N'needs_review' END, 1, 0,
       N'{"drawing_number":"' + r.num + N'","drawing_number_core":"' + r.num
           + N'","sheet_number":"' + r.sheet + N'","revision":"' + r.code
           + N'","description":"' + d.title + N'","contractor":"italimpianti",'
           + N'"size":"A1","scale":"1:50","issue":"AS BUILT","item_number":[]}',
       N'{"drawing_number":"' + r.num + N'","sheet_number":"' + r.sheet
           + N'","revision":"' + r.code + N'","description":"' + d.title + N'"}',
       N'{"bill_of_material":[],"revision_list":[],"reference_dwg":[],"other_texts":[]}',
       N'{"bill_of_material":[],"revision_list":[],"reference_dwg":[],"other_texts":[]}',
       DATEADD(day, -30 * (d.n - r.pos), @now),
       DATEADD(day, -30 * (d.n - r.pos), @now),
       DATEADD(day, -30 * (d.n - r.pos), @now)
  FROM #revisions r
  JOIN #drawings d ON d.num = r.num AND d.sheet = r.sheet
  JOIN documents doc
    ON doc.full_number = r.num + CASE WHEN r.sheet <> N'' THEN N'-' + r.sheet ELSE N'' END;

-- The newest revision is the document's latest, as the pipeline would record it.
UPDATE doc
   SET latest_revision_id = rev.id,
       latest_revision_code = rev.revision_code,
       revision_count = d.n
  FROM documents doc
  JOIN revisions rev ON rev.document_id = doc.id AND rev.is_latest = 1
                    AND rev.content_sha256 LIKE N'final-review-test-%'
  JOIN #drawings d
    ON doc.full_number = d.num + CASE WHEN d.sheet <> N'' THEN N'-' + d.sheet ELSE N'' END;

DROP TABLE #drawings;
DROP TABLE #revisions;

COMMIT TRANSACTION;

-- What was made: one line per drawing, and whether the page should show it.
SELECT d.full_number, d.revision_count AS revisions, d.latest_revision_code AS latest,
       CASE WHEN r.warning_category = N'needs_review' THEN N'no (needs review)' ELSE N'yes' END
         AS on_final_review_page
  FROM documents d JOIN revisions r ON r.id = d.latest_revision_id
 WHERE d.full_number LIKE N'99-01-01-%'
 ORDER BY d.full_number;
GO
