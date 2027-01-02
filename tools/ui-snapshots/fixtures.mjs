// Fixed sample data served in place of the backend, so screenshots need no backend,
// models or Ollama, and look the same on every run. Shapes follow backend/app/models.py.

const ASSESSMENT_PHOTO = 'a1b2c3d4-0001-4000-8000-000000000001';
const ASSESSMENT_CELLS = 'a1b2c3d4-0002-4000-8000-000000000002';
const ASSESSMENT_ECOLOGY = 'a1b2c3d4-0003-4000-8000-000000000003';

const DOCS = [
  {
    id: 'd0c00001-0000-4000-8000-000000000001',
    title: 'Biology for Year 10, chapters 3 to 5',
    doc_type: 'textbook',
    filename: 'biology-y10-ch3-5.pdf',
    file_size: 8_412_331,
    total_pages: 96,
    total_chunks: 412,
    status: 'ready',
    error_message: null,
    created_at: '2026-11-02T09:14:00Z',
    indexed_at: '2026-11-02T09:16:40Z',
  },
  {
    id: 'd0c00002-0000-4000-8000-000000000002',
    title: 'Photosynthesis lecture notes',
    doc_type: 'lecture_notes',
    filename: 'photosynthesis-notes.docx',
    file_size: 412_908,
    total_pages: 14,
    total_chunks: 58,
    status: 'ready',
    error_message: null,
    created_at: '2026-11-03T14:30:00Z',
    indexed_at: '2026-11-03T14:31:05Z',
  },
  {
    id: 'd0c00003-0000-4000-8000-000000000003',
    title: 'Science syllabus 2026',
    doc_type: 'syllabus',
    filename: 'science-syllabus-2026.pdf',
    file_size: 1_204_551,
    total_pages: 22,
    total_chunks: 81,
    status: 'ready',
    error_message: null,
    created_at: '2026-11-04T08:05:00Z',
    indexed_at: '2026-11-04T08:06:12Z',
  },
  {
    id: 'd0c00004-0000-4000-8000-000000000004',
    title: 'Ecosystems reference',
    doc_type: 'reference_book',
    filename: 'ecosystems-reference.pdf',
    file_size: 15_880_102,
    total_pages: null,
    total_chunks: 0,
    status: 'processing',
    error_message: null,
    created_at: '2026-12-01T10:12:00Z',
    indexed_at: null,
  },
];

function criterion(id, order, name, description, max, questionId) {
  return { id, order_index: order, name, description, max_marks: max, question_id: questionId };
}

const PHOTO_Q1 = 'q0000001-0000-4000-8000-000000000001';
const PHOTO_Q2 = 'q0000002-0000-4000-8000-000000000002';
const PHOTO_CRITERIA = [
  criterion('c01', 0, 'Inputs and outputs', 'Names carbon dioxide and water as inputs and glucose and oxygen as outputs.', 4, PHOTO_Q1),
  criterion('c02', 1, 'Role of light and chlorophyll', 'Explains that chlorophyll absorbs light energy that drives the reaction.', 3, PHOTO_Q1),
  criterion('c03', 2, 'Limiting factors', 'Identifies light intensity, CO2 concentration and temperature as limiting factors.', 3, PHOTO_Q2),
  criterion('c04', 3, 'Use of evidence', 'Interprets the graph to say which factor limits the rate at each point.', 2, PHOTO_Q2),
];

const ASSESSMENTS = [
  {
    id: ASSESSMENT_PHOTO,
    title: 'Photosynthesis end-of-unit test',
    question: 'Describe photosynthesis and the factors that limit its rate.',
    model_answer: '',
    total_marks: 12,
    doc_scope: 'ALL',
    criteria: PHOTO_CRITERIA,
    questions: [
      {
        id: PHOTO_Q1,
        assessment_id: ASSESSMENT_PHOTO,
        question_order: 1,
        question_text: 'Describe the process of photosynthesis, including its inputs, outputs and the role of chlorophyll.',
        model_answer: 'Plants take in carbon dioxide and water. Chlorophyll in the chloroplasts absorbs light energy, which is used to convert them into glucose, releasing oxygen as a by-product.',
        max_marks: 7,
        criteria: PHOTO_CRITERIA.slice(0, 2),
      },
      {
        id: PHOTO_Q2,
        assessment_id: ASSESSMENT_PHOTO,
        question_order: 2,
        question_text: 'Using the graph, explain which factor limits the rate of photosynthesis at points A and B.',
        model_answer: 'At A the rate rises with light intensity, so light is limiting. At B the curve has levelled off, so CO2 concentration or temperature is limiting.',
        max_marks: 5,
        criteria: PHOTO_CRITERIA.slice(2),
      },
    ],
    created_at: '2026-11-05T11:00:00Z',
    updated_at: '2026-11-20T16:45:00Z',
  },
  {
    id: ASSESSMENT_CELLS,
    title: 'Cell structure quiz',
    question: 'Compare plant and animal cells.',
    model_answer: 'Both have a nucleus, cytoplasm, cell membrane and mitochondria. Plant cells also have a cell wall, chloroplasts and a permanent vacuole.',
    total_marks: 6,
    doc_scope: 'ALL',
    criteria: [
      criterion('c11', 0, 'Shared structures', 'Lists the structures found in both plant and animal cells.', 3, null),
      criterion('c12', 1, 'Plant-only structures', 'Names the cell wall, chloroplasts and permanent vacuole.', 3, null),
    ],
    questions: [],
    created_at: '2026-11-08T09:30:00Z',
    updated_at: '2026-11-08T09:30:00Z',
  },
  {
    id: ASSESSMENT_ECOLOGY,
    title: 'Food webs and energy transfer',
    question: 'Explain why food chains rarely have more than five trophic levels.',
    model_answer: 'Energy is lost at each trophic level through respiration, movement and heat, so only about 10% passes on and too little remains to support further levels.',
    total_marks: 5,
    doc_scope: 'ALL',
    criteria: [
      criterion('c21', 0, 'Energy loss', 'States that energy is lost at each level through respiration and heat.', 3, null),
      criterion('c22', 1, 'Ten percent rule', 'Gives the approximate fraction of energy passed on.', 2, null),
    ],
    questions: [],
    created_at: '2026-11-12T13:15:00Z',
    updated_at: '2026-11-12T13:15:00Z',
  },
];

const SUMMARIES = [
  ['r0000001', '2026-12-10T15:42:00Z', 'file', 'amira-k-photosynthesis.pdf', ASSESSMENT_PHOTO, 9.5, 12, true],
  ['r0000002', '2026-12-10T15:39:00Z', 'file', 'ben-o-photosynthesis.pdf', ASSESSMENT_PHOTO, 11, 12, false],
  ['r0000003', '2026-12-10T15:37:00Z', 'file', 'chen-l-photosynthesis.docx', ASSESSMENT_PHOTO, 6, 12, true],
  ['r0000004', '2026-12-09T10:05:00Z', 'text', null, ASSESSMENT_CELLS, 5, 6, false],
  ['r0000005', '2026-12-09T10:01:00Z', 'file', 'dara-m-cells.pdf', ASSESSMENT_CELLS, 3, 6, false],
  ['r0000006', '2026-12-08T09:20:00Z', 'file', 'eli-s-foodwebs.pdf', ASSESSMENT_ECOLOGY, 4, 5, false],
  ['r0000007', '2026-12-08T09:18:00Z', 'file', 'farah-n-foodwebs.pdf', ASSESSMENT_ECOLOGY, 2, 5, true],
].map(([id, created_at, submission_type, submission_filename, assessment_id, total_score, max_score, review]) => ({
  id: `${id}-0000-4000-8000-000000000000`,
  created_at,
  submission_type,
  submission_filename,
  assessment_id,
  assessment_title: ASSESSMENTS.find((a) => a.id === assessment_id).title,
  total_score,
  max_score,
  percentage: Math.round((total_score / max_score) * 1000) / 10,
  requires_teacher_review: review,
}));

const CITATION_TEXTBOOK = {
  document_id: DOCS[0].id,
  document_title: DOCS[0].title,
  page_number: 41,
  snippet: 'Chlorophyll absorbs mainly red and blue light. The energy it captures is used to split water and to reduce carbon dioxide to glucose.',
  similarity_score: 0.87,
};
const CITATION_NOTES = {
  document_id: DOCS[1].id,
  document_title: DOCS[1].title,
  page_number: 6,
  snippet: 'A limiting factor is the factor in shortest supply. Increasing it raises the rate; increasing any other factor has no effect.',
  similarity_score: 0.81,
};

function graded(name, max, awarded, reason, feedback, extra = {}) {
  return {
    criterion_name: name,
    max_marks: max,
    awarded_marks: awarded,
    awarded_percentage: Math.round((awarded / max) * 1000) / 10,
    reason,
    feedback,
    contradictions_detected: [],
    missing_concepts: [],
    present_concepts: [],
    uce_signals: { understanding: 0.82, clarity: 0.76, expression: 0.8 },
    supporting_citations: [],
    ...extra,
  };
}

const Q1_BREAKDOWN = [
  graded('Inputs and outputs', 4, 4, 'All four substances are named correctly.', 'Clear and complete.', {
    present_concepts: ['carbon dioxide', 'water', 'glucose', 'oxygen'],
    supporting_citations: [CITATION_TEXTBOOK],
  }),
  graded('Role of light and chlorophyll', 3, 2, 'Light absorption is described but its role in driving the reaction is vague.', 'Say what the absorbed light energy is used for.', {
    missing_concepts: ['light energy drives the conversion'],
    supporting_citations: [CITATION_TEXTBOOK],
  }),
];
const Q2_BREAKDOWN = [
  graded('Limiting factors', 3, 2.5, 'Light intensity and CO2 are identified; temperature is only implied.', 'Name temperature as a limiting factor explicitly.', {
    missing_concepts: ['temperature'],
    supporting_citations: [CITATION_NOTES],
  }),
  graded('Use of evidence', 2, 1, 'Point A is read correctly; the answer says light still limits at point B.', 'At B the curve is flat, so light is no longer the limiting factor.', {
    contradictions_detected: ['States that light intensity limits the rate on the plateau at B.'],
    supporting_citations: [CITATION_NOTES],
  }),
];

const STUDENT_TEXT = [
  '1. Photosynthesis happens in the chloroplasts. The plant takes in carbon dioxide from the air and water from the soil and makes glucose and oxygen. Chlorophyll absorbs light.',
  '2. At point A the rate goes up as light increases so light is the limiting factor. At point B light is still limiting because the plant needs more light, and carbon dioxide could also limit it.',
].join('\n\n');

const FULL_RECORD = {
  ...SUMMARIES[0],
  student_text: STUDENT_TEXT,
  criterion_breakdown: [...Q1_BREAKDOWN, ...Q2_BREAKDOWN],
  overall_feedback: 'A solid answer that names every input and output. To reach full marks, explain what the light energy is used for, and read the plateau on the graph as a sign that another factor has become limiting.',
  review_reasons: ['A statement in question 2 contradicts the reference material: light intensity is not limiting on the plateau.'],
  citations: [CITATION_TEXTBOOK, CITATION_NOTES],
  provenance: {
    embedding_model: 'BAAI/bge-small-en-v1.5',
    reranker_model: 'cross-encoder/ms-marco-MiniLM-L-6-v2',
    nli_model: 'cross-encoder/nli-deberta-v3-small',
    feedback_mode: 'hybrid',
    ollama_calls: 4,
    text_sha: '9f2c41d8e0b7',
    stage_durations: { numerical_scoring_ms: 1840, feedback_generation_ms: 6210, total_grading_ms: 8320 },
  },
  question_results: [
    {
      question_id: PHOTO_Q1,
      question_order: 1,
      question_text: ASSESSMENTS[0].questions[0].question_text,
      model_answer: ASSESSMENTS[0].questions[0].model_answer,
      student_answer_slice: STUDENT_TEXT.split('\n\n')[0],
      awarded_marks: 6,
      max_marks: 7,
      percentage: 85.7,
      criterion_breakdown: Q1_BREAKDOWN,
      requires_teacher_review: false,
      review_reasons: [],
      feedback: '',
      question_feedback: 'Every substance is named. Add one sentence on how the captured light energy is used.',
      citations: [CITATION_TEXTBOOK],
    },
    {
      question_id: PHOTO_Q2,
      question_order: 2,
      question_text: ASSESSMENTS[0].questions[1].question_text,
      model_answer: ASSESSMENTS[0].questions[1].model_answer,
      student_answer_slice: STUDENT_TEXT.split('\n\n')[1],
      awarded_marks: 3.5,
      max_marks: 5,
      percentage: 70,
      criterion_breakdown: Q2_BREAKDOWN,
      requires_teacher_review: true,
      review_reasons: ['Contradiction with the reference material at point B.'],
      feedback: '',
      question_feedback: 'Point A is right. On the plateau at B, light is no longer limiting: CO2 or temperature is.',
      citations: [CITATION_NOTES],
    },
  ],
};

const HEALTH = {
  status: 'healthy',
  ollama_ready: true,
  ollama_model: 'llama3.1:8b',
  models_status: { embedding: true, reranker: true, nli: true },
  storage_status: { database: 'ok', vector_store: 'ok' },
};

/**
 * Answers one /api request. Returns { status, body } or null when nothing matches,
 * in which case the caller answers 404 so a missing fixture shows up in the screenshot.
 */
const CONNECTORS = [
  {
    provider: 'classroom', name: 'Google Classroom', configured: true, connected: false,
    client_id: 'satyank-desktop.apps.googleusercontent.com', uses_school_app: false,
    redirect_uri: 'http://127.0.0.1:8000/connections/classroom/callback', admin_consent_url: null,
  },
  {
    provider: 'teams', name: 'Microsoft Teams', configured: false, connected: false,
    client_id: null, uses_school_app: false,
    redirect_uri: 'http://localhost:8000/connections/teams/callback', admin_consent_url: null,
  },
];

// Signed in as the teacher whose computer it is (Individual mode), as the desktop app is
const OWNER = {
  id: 'u-owner', username: 'mehta', display_name: 'Ms Mehta', email: null, role: 'teacher', is_owner: true, manages_all: true,
  disabled: false, has_password: false, created_at: '2026-09-01T08:00:00+00:00',
  last_login_at: '2026-11-18T08:55:00+00:00',
};
const PEOPLE = [
  OWNER,
  {
    id: 'u-t1', username: 'r.iyer', display_name: 'Rahul Iyer', email: 'r.iyer@school.example', role: 'teacher',
    is_owner: false, disabled: false, has_password: true, created_at: '2026-09-02T08:00:00+00:00',
    last_login_at: '2026-11-17T14:10:00+00:00',
  },
  {
    id: 'u-s1', username: '10b-07', display_name: 'Asha Rao', email: null, role: 'student', is_owner: false,
    disabled: false, has_password: false, created_at: '2026-11-18T08:58:00+00:00', last_login_at: null,
  },
];
const AUDIT = [
  { id: 3, at: '2026-11-18T08:58:00+00:00', event: 'code_issued', username: '10b-07', ip: null, detail: '' },
  { id: 2, at: '2026-11-18T08:58:00+00:00', event: 'user_created', username: '10b-07', ip: null, detail: 'role=student' },
  { id: 1, at: '2026-11-18T08:55:00+00:00', event: 'signin', username: 'mehta', ip: '127.0.0.1', detail: 'sign-in link' },
];

export function answer(method, url) {
  const { pathname, searchParams } = new URL(url);
  const path = pathname.replace(/^.*?\/api/, '').replace(/\/+$/, '') || '/';
  if (method !== 'GET') return { status: 200, body: {} };

  if (path === '/auth/state') {
    return { status: 200, body: { mode: 'individual', user: OWNER, needs_setup: false, no_accounts: false, providers: [] } };
  }
  if (path === '/admin/classroom') {
    return { status: 200, body: { running: true, available: true, port: 8443, code: 'K7QM-3XWD', addresses: ['192.168.1.20', 'staffroom-pc.local'] } };
  }
  if (path === '/admin/users') return { status: 200, body: { users: PEOPLE, total: PEOPLE.length } };
  if (path === '/admin/join-code') return { status: 200, body: { code: null } };
  if (path === '/classes/requests') return { status: 200, body: { waiting: 0, school_code: null } };
  if (path === '/admin/audit') return { status: 200, body: { events: AUDIT } };

  if (path === '/health') return { status: 200, body: HEALTH };
  if (path === '/documents') return { status: 200, body: { documents: DOCS, total: DOCS.length } };
  if (path === '/assessments') return { status: 200, body: { assessments: ASSESSMENTS, total: ASSESSMENTS.length } };

  const assessment = path.match(/^\/assessments\/([^/]+)$/);
  if (assessment) {
    const found = ASSESSMENTS.find((a) => a.id === assessment[1]);
    return found ? { status: 200, body: found } : { status: 404, body: { detail: 'Assessment not found' } };
  }

  if (path === '/grading/batches') return { status: 200, body: { batches: [] } };

  // Connect your school: neither platform connected, Google set up, Teams not yet
  if (path === '/connections') return { status: 200, body: { connectors: CONNECTORS } };

  if (path === '/grading/records/summary') {
    const assessmentId = searchParams.get('assessment_id');
    const limit = Number(searchParams.get('limit') || 25);
    const offset = Number(searchParams.get('offset') || 0);
    const all = assessmentId ? SUMMARIES.filter((s) => s.assessment_id === assessmentId) : SUMMARIES;
    return { status: 200, body: { items: all.slice(offset, offset + limit), total: all.length, limit, offset } };
  }

  const record = path.match(/^\/grading\/records\/([^/]+)$/);
  if (record) {
    const summary = SUMMARIES.find((s) => s.id === decodeURIComponent(record[1]));
    if (!summary) return { status: 404, body: { detail: 'Record not found' } };
    // Every record opens with the same full breakdown; only the first one is screenshotted
    return { status: 200, body: { ...FULL_RECORD, ...summary } };
  }

  return null;
}
