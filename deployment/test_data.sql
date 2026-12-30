-- ═══════════════════════════════════════════════════════════════════════════
-- Test data: four set-aside sheets, and two drawings with several revisions
-- for «اسناد بازنگری نهایی». SQL Server (T-SQL).
--
-- Run it (from the deployment/ folder on the server; the password is
-- MSSQL_SA_PASSWORD from .env):
--   docker compose exec -T sqlserver /opt/mssql-tools18/bin/sqlcmd -C -b -f 65001 \
--       -U sa -P '<password>' -d naghshekhani < test_data.sql
--
-- Safe to run again: it first removes what an earlier run of this file made.
-- ═══════════════════════════════════════════════════════════════════════════
SET NOCOUNT ON;
SET XACT_ABORT ON;
BEGIN TRANSACTION;

-- ── CLEAN-UP: what an earlier run of this file made ────────────────────────
DELETE FROM revisions WHERE uuid LIKE N'rev-set-aside-%' OR uuid LIKE N'rev-final-%';
DELETE FROM documents WHERE uuid IN (N'doc-final-1', N'doc-final-2');

DECLARE @now DATETIME2(6) = SYSUTCDATETIME();

-- ── Set aside («کنارگذاشته شده») ───────────────────────────────────────────
INSERT INTO revisions (uuid, revision_code, revision_rank, is_latest, is_edited, status,
    dirty_reason, dirty_detail, source_filename, content_sha256, created_at, updated_at)
VALUES
  (N'rev-set-aside-1', N'A', 100, 0, 0, N'dirty', N'no_title_block', N'Could not locate title block in image', N'TEST-34-04-01-M-U4-901.pdf', N'test001', @now, @now),
  (N'rev-set-aside-2', N'A', 100, 0, 0, N'dirty', N'unreadable_number', N'Drawing number is illegible', N'TEST-34-04-01-M-U4-902.pdf', N'test002', @now, @now),
  (N'rev-set-aside-3', N'A', 100, 0, 0, N'dirty', N'invalid_structure', N'Non-standard drawing format', N'TEST-34-04-01-M-U4-903.pdf', N'test003', @now, @now),
  (N'rev-set-aside-4', N'A', 100, 0, 0, N'dirty', N'missing_required_field', N'Contractor field is empty', N'TEST-34-04-01-M-U4-904.pdf', N'test004', @now, @now);

-- ── Document 1: three revisions, A, B, C ───────────────────────────────────
INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number, description, size,
    contractor, tree_group, tree_unit, tree_section, tree_dept, tree_subdept,
    latest_revision_code, revision_count, reference_count, created_at, updated_at)
VALUES (N'doc-final-1', N'34-05-01-E-U5-100', N'34-05-01-E-U5-100', N'', N'ELECTRICAL SINGLE LINE DIAGRAM',
    N'A1', N'TECHNIP', N'34', N'05', N'01', N'E', N'U5', N'', 0, 0, @now, @now);

DECLARE @doc1 INT = (SELECT id FROM documents WHERE uuid = N'doc-final-1');

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, is_edited,
    source_filename, content_sha256, title_block, text_structured, created_at, updated_at, processed_at)
VALUES
  (N'rev-final-1a', @doc1, N'A', 100, N'ready', 0, 0, N'TEST-34-05-01-E-U5-100-A.pdf', N'test100a',
   N'{"drawing_number":"34-05-01-E-U5-100","revision":"A","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}',
   N'{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"}],"reference_dwg":[],"other_texts":[]}',
   DATEADD(day, -60, @now), DATEADD(day, -60, @now), DATEADD(day, -60, @now)),
  (N'rev-final-1b', @doc1, N'B', 111, N'ready', 0, 0, N'TEST-34-05-01-E-U5-100-B.pdf', N'test100b',
   N'{"drawing_number":"34-05-01-E-U5-100","revision":"B","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}',
   N'{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"},{"revision":"B","date":"2023-04-20","description":"DESIGN CHANGES"}],"reference_dwg":[],"other_texts":[]}',
   DATEADD(day, -30, @now), DATEADD(day, -30, @now), DATEADD(day, -30, @now)),
  (N'rev-final-1c', @doc1, N'C', 122, N'ready', 1, 0, N'TEST-34-05-01-E-U5-100-C.pdf', N'test100c',
   N'{"drawing_number":"34-05-01-E-U5-100","revision":"C","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}',
   N'{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"},{"revision":"B","date":"2023-04-20","description":"DESIGN CHANGES"},{"revision":"C","date":"2023-08-10","description":"AS BUILT"}],"reference_dwg":[],"other_texts":[]}',
   DATEADD(day, -5, @now), DATEADD(day, -5, @now), DATEADD(day, -5, @now));

UPDATE documents
   SET latest_revision_id = (SELECT id FROM revisions WHERE uuid = N'rev-final-1c'),
       latest_revision_code = N'C', revision_count = 3, updated_at = @now
 WHERE id = @doc1;

-- ── Document 2: two revisions, A, B ────────────────────────────────────────
INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number, description, size,
    contractor, tree_group, tree_unit, tree_section, tree_dept, tree_subdept,
    latest_revision_code, revision_count, reference_count, created_at, updated_at)
VALUES (N'doc-final-2', N'34-05-01-M-U5-200', N'34-05-01-M-U5-200', N'', N'PIPING ISOMETRIC DRAWING',
    N'A0', N'PETROFAC', N'34', N'05', N'01', N'M', N'U5', N'', 0, 0, @now, @now);

DECLARE @doc2 INT = (SELECT id FROM documents WHERE uuid = N'doc-final-2');

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, is_edited,
    source_filename, content_sha256, title_block, text_structured, created_at, updated_at, processed_at)
VALUES
  (N'rev-final-2a', @doc2, N'A', 100, N'ready', 0, 0, N'TEST-34-05-01-M-U5-200-A.pdf', N'test200a',
   N'{"drawing_number":"34-05-01-M-U5-200","revision":"A","description":"PIPING ISOMETRIC DRAWING","size":"A0","contractor":"PETROFAC"}',
   N'{"bill_of_material":[{"item":"1","description":"PIPE 6 INCH","qty":"12"}],"revision_list":[{"revision":"A","date":"2023-03-10","description":"ISSUED FOR APPROVAL"}],"reference_dwg":[],"other_texts":[]}',
   DATEADD(day, -45, @now), DATEADD(day, -45, @now), DATEADD(day, -45, @now)),
  (N'rev-final-2b', @doc2, N'B', 111, N'ready', 1, 0, N'TEST-34-05-01-M-U5-200-B.pdf', N'test200b',
   N'{"drawing_number":"34-05-01-M-U5-200","revision":"B","description":"PIPING ISOMETRIC DRAWING","size":"A0","contractor":"PETROFAC"}',
   N'{"bill_of_material":[{"item":"1","description":"PIPE 6 INCH","qty":"15"}],"revision_list":[{"revision":"A","date":"2023-03-10","description":"ISSUED FOR APPROVAL"},{"revision":"B","date":"2023-06-15","description":"ISSUED FOR CONSTRUCTION"}],"reference_dwg":[],"other_texts":[]}',
   DATEADD(day, -10, @now), DATEADD(day, -10, @now), DATEADD(day, -10, @now));

UPDATE documents
   SET latest_revision_id = (SELECT id FROM revisions WHERE uuid = N'rev-final-2b'),
       latest_revision_code = N'B', revision_count = 2, updated_at = @now
 WHERE id = @doc2;

COMMIT TRANSACTION;
GO
