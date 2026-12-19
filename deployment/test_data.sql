-- Test data for "کنارگذاشته شده" (Set Aside/Rejected)
INSERT INTO revisions (uuid, revision_code, status, dirty_reason, dirty_detail, source_filename, content_sha256, created_at, updated_at)
VALUES 
  ('rev-set-aside-1', 'A', 'dirty', 'no_title_block', 'Could not locate title block in image', 'TEST-34-04-01-M-U4-901.pdf', 'test001', NOW(), NOW()),
  ('rev-set-aside-2', 'A', 'dirty', 'unreadable_number', 'Drawing number is illegible', 'TEST-34-04-01-M-U4-902.pdf', 'test002', NOW(), NOW()),
  ('rev-set-aside-3', 'A', 'dirty', 'invalid_structure', 'Non-standard drawing format', 'TEST-34-04-01-M-U4-903.pdf', 'test003', NOW(), NOW()),
  ('rev-set-aside-4', 'A', 'dirty', 'missing_required_field', 'Contractor field is empty', 'TEST-34-04-01-M-U4-904.pdf', 'test004', NOW(), NOW());

-- Document 1: Multiple revisions for Final Review (3 revisions: A, B, C)
INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number, description, size, contractor, tree_group, tree_unit, tree_section, tree_dept, tree_subdept, created_at, updated_at)
VALUES ('doc-final-1', '34-05-01-E-U5-100', '34-05-01-E-U5-100', '', 'ELECTRICAL SINGLE LINE DIAGRAM', 'A1', 'TECHNIP', '34', '05', '01', 'E', 'U5', NOW(), NOW());

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, source_filename, content_sha256, 
  title_block, text_structured, created_at, updated_at, processed_at)
SELECT 
  'rev-final-1a', 
  id, 
  'A', 
  10, 
  'ready', 
  false, 
  'TEST-34-05-01-E-U5-100-A.pdf', 
  'test100a',
  '{"drawing_number":"34-05-01-E-U5-100","revision":"A","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}'::jsonb,
  '{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"}],"reference_dwg":[],"other_texts":[]}'::jsonb,
  NOW() - INTERVAL '60 days',
  NOW() - INTERVAL '60 days',
  NOW() - INTERVAL '60 days'
FROM documents WHERE uuid = 'doc-final-1';

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, source_filename, content_sha256,
  title_block, text_structured, created_at, updated_at, processed_at)
SELECT 
  'rev-final-1b', 
  id, 
  'B', 
  20, 
  'ready', 
  false, 
  'TEST-34-05-01-E-U5-100-B.pdf', 
  'test100b',
  '{"drawing_number":"34-05-01-E-U5-100","revision":"B","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}'::jsonb,
  '{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"},{"revision":"B","date":"2023-04-20","description":"DESIGN CHANGES"}],"reference_dwg":[],"other_texts":[]}'::jsonb,
  NOW() - INTERVAL '30 days',
  NOW() - INTERVAL '30 days',
  NOW() - INTERVAL '30 days'
FROM documents WHERE uuid = 'doc-final-1';

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, source_filename, content_sha256,
  title_block, text_structured, created_at, updated_at, processed_at)
SELECT 
  'rev-final-1c', 
  id, 
  'C', 
  30, 
  'ready', 
  true, 
  'TEST-34-05-01-E-U5-100-C.pdf', 
  'test100c',
  '{"drawing_number":"34-05-01-E-U5-100","revision":"C","description":"ELECTRICAL SINGLE LINE DIAGRAM","size":"A1","contractor":"TECHNIP"}'::jsonb,
  '{"bill_of_material":[],"revision_list":[{"revision":"A","date":"2023-01-15","description":"ISSUED FOR CONSTRUCTION"},{"revision":"B","date":"2023-04-20","description":"DESIGN CHANGES"},{"revision":"C","date":"2023-08-10","description":"AS BUILT"}],"reference_dwg":[],"other_texts":[]}'::jsonb,
  NOW() - INTERVAL '5 days',
  NOW() - INTERVAL '5 days',
  NOW() - INTERVAL '5 days'
FROM documents WHERE uuid = 'doc-final-1';

UPDATE documents 
SET latest_revision_id = (SELECT id FROM revisions WHERE uuid = 'rev-final-1c'),
    latest_revision_code = 'C',
    revision_count = 3,
    updated_at = NOW()
WHERE uuid = 'doc-final-1';

-- Document 2: Multiple revisions for Final Review (2 revisions: A, B)
INSERT INTO documents (uuid, full_number, drawing_number_core, sheet_number, description, size, contractor, tree_group, tree_unit, tree_section, tree_dept, tree_subdept, created_at, updated_at)
VALUES ('doc-final-2', '34-05-01-M-U5-200', '34-05-01-M-U5-200', '', 'PIPING ISOMETRIC DRAWING', 'A0', 'PETROFAC', '34', '05', '01', 'M', 'U5', NOW(), NOW());

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, source_filename, content_sha256,
  title_block, text_structured, created_at, updated_at, processed_at)
SELECT 
  'rev-final-2a', 
  id, 
  'A', 
  10, 
  'ready', 
  false, 
  'TEST-34-05-01-M-U5-200-A.pdf', 
  'test200a',
  '{"drawing_number":"34-05-01-M-U5-200","revision":"A","description":"PIPING ISOMETRIC DRAWING","size":"A0","contractor":"PETROFAC"}'::jsonb,
  '{"bill_of_material":[{"item":"1","description":"PIPE 6 INCH","qty":"12"}],"revision_list":[{"revision":"A","date":"2023-03-10","description":"ISSUED FOR APPROVAL"}],"reference_dwg":[],"other_texts":[]}'::jsonb,
  NOW() - INTERVAL '45 days',
  NOW() - INTERVAL '45 days',
  NOW() - INTERVAL '45 days'
FROM documents WHERE uuid = 'doc-final-2';

INSERT INTO revisions (uuid, document_id, revision_code, revision_rank, status, is_latest, source_filename, content_sha256,
  title_block, text_structured, created_at, updated_at, processed_at)
SELECT 
  'rev-final-2b', 
  id, 
  'B', 
  20, 
  'ready', 
  true, 
  'TEST-34-05-01-M-U5-200-B.pdf', 
  'test200b',
  '{"drawing_number":"34-05-01-M-U5-200","revision":"B","description":"PIPING ISOMETRIC DRAWING","size":"A0","contractor":"PETROFAC"}'::jsonb,
  '{"bill_of_material":[{"item":"1","description":"PIPE 6 INCH","qty":"15"}],"revision_list":[{"revision":"A","date":"2023-03-10","description":"ISSUED FOR APPROVAL"},{"revision":"B","date":"2023-06-15","description":"ISSUED FOR CONSTRUCTION"}],"reference_dwg":[],"other_texts":[]}'::jsonb,
  NOW() - INTERVAL '10 days',
  NOW() - INTERVAL '10 days',
  NOW() - INTERVAL '10 days'
FROM documents WHERE uuid = 'doc-final-2';

UPDATE documents 
SET latest_revision_id = (SELECT id FROM revisions WHERE uuid = 'rev-final-2b'),
    latest_revision_code = 'B',
    revision_count = 2,
    updated_at = NOW()
WHERE uuid = 'doc-final-2';