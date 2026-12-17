import React, { useState, useEffect, useMemo, useRef } from 'react';
import {
  ChartColumn,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  Eye,
  EyeOff,
  FileText,
  PenLine,
  RefreshCw,
  Trash2,
  TriangleAlert,
} from 'lucide-react';
import { api, isAbortError } from '../api';
import ConfirmModal from './ConfirmModal';
import GradeDetail, { CopyFeedbackButton } from './ui/GradeDetail';
import {
  Alert,
  EmptyState,
  LoadingRow,
  PageHeader,
  SearchInput,
  formatDateTime,
  formatMark,
  percentOf,
  scoreBand,
} from './ui';

const PAGE_SIZE = 25;

const recordName = (rec) =>
  rec.submission_filename || (rec.submission_type === 'text' ? 'Pasted answer' : 'Uploaded file');

export default function ResultsReview({ assessments, result, onNewEvaluation }) {
  const [activeResult, setActiveResult] = useState(result);
  // One page of record summaries; the full record is fetched when one is opened
  const [records, setRecords] = useState([]);
  const [totalRecords, setTotalRecords] = useState(0);
  const [page, setPage] = useState(0);
  const [openingRecordId, setOpeningRecordId] = useState(null);
  const openRequest = useRef(null);
  const [selectedRecordIds, setSelectedRecordIds] = useState([]);
  const [selectedAssessmentFilter, setSelectedAssessmentFilter] = useState('');
  const [loadingRecords, setLoadingRecords] = useState(false);
  const [recordsError, setRecordsError] = useState(null);
  const [confirmBulkDelete, setConfirmBulkDelete] = useState(false);
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const recordsRequest = useRef(null);

  // Deleting chosen rows or the open one asks first, in the same dialog as bulk delete
  const [pendingDelete, setPendingDelete] = useState(null); // { ids: [...], label }
  const [deletingSome, setDeletingSome] = useState(false);

  // Client-side narrowing of the loaded page
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('all'); // all | review | verified
  const [showAnswer, setShowAnswer] = useState(false);
  // The page whose records are on screen, and where Previous/Next waits to land after a page change
  const [loadedPage, setLoadedPage] = useState(null);
  const pendingEdge = useRef(null); // { page, which: 'first' | 'last' }

  // Set for O(1) "is this row selected" checks while rendering the list
  const selectedIdSet = useMemo(() => new Set(selectedRecordIds), [selectedRecordIds]);

  // Synchronize activeResult when parent provides a new result
  useEffect(() => {
    setActiveResult(result);
  }, [result]);

  // A newer load (filter change, refresh) cancels the one still running, so an older
  // response can never overwrite the records of the current filter.
  const loadRecords = async (assessmentId = selectedAssessmentFilter, pageIndex = page) => {
    recordsRequest.current?.abort();
    const controller = new AbortController();
    recordsRequest.current = controller;
    setLoadingRecords(true);
    setRecordsError(null);
    setSelectedRecordIds([]);
    try {
      const data = await api.fetchGradingRecordSummaries(
        { assessmentId, limit: PAGE_SIZE, offset: pageIndex * PAGE_SIZE },
        controller.signal
      );
      if (data.items.length === 0 && pageIndex > 0 && data.total > 0) {
        // This page emptied (e.g. after deleting its records): show the last page instead
        setPage(Math.ceil(data.total / PAGE_SIZE) - 1);
        return;
      }
      setRecords(data.items);
      setTotalRecords(data.total);
      setLoadedPage(pageIndex);
    } catch (err) {
      if (isAbortError(err)) return;
      console.error('Failed to fetch grading records:', err);
      setRecordsError(err.message || 'Could not load graded answers.');
    } finally {
      if (recordsRequest.current === controller) {
        recordsRequest.current = null;
        setLoadingRecords(false);
      }
    }
  };

  useEffect(() => {
    loadRecords(selectedAssessmentFilter, page);
  }, [selectedAssessmentFilter, page]);

  useEffect(() => () => {
    recordsRequest.current?.abort();
    openRequest.current?.abort();
  }, []);

  const pageCount = Math.max(1, Math.ceil(totalRecords / PAGE_SIZE));
  const firstShown = totalRecords === 0 ? 0 : page * PAGE_SIZE + 1;
  const lastShown = page * PAGE_SIZE + records.length;

  const handleOpenRecord = async (summary) => {
    openRequest.current?.abort();
    const controller = new AbortController();
    openRequest.current = controller;
    setOpeningRecordId(summary.id);
    setRecordsError(null);
    try {
      const full = await api.getGradingRecord(summary.id, controller.signal);
      setActiveResult(full);
    } catch (err) {
      if (isAbortError(err)) return;
      console.error('Failed to load grading record:', err);
      setRecordsError(err.message || 'Could not open this graded answer.');
    } finally {
      if (openRequest.current === controller) {
        openRequest.current = null;
        setOpeningRecordId(null);
      }
    }
  };

  const handleBulkDelete = async () => {
    try {
      setBulkDeleting(true);
      await api.deleteGradingRecords(selectedAssessmentFilter);
      if (activeResult && (!selectedAssessmentFilter || activeResult.assessment_id === selectedAssessmentFilter)) {
        setActiveResult(null);
      }
      setConfirmBulkDelete(false);
      await loadRecords(selectedAssessmentFilter);
    } catch (err) {
      console.error('Failed to delete grading records:', err);
      setConfirmBulkDelete(false);
      setRecordsError(err.message || 'Could not delete the graded answers.');
    } finally {
      setBulkDeleting(false);
    }
  };

  const handlePendingDelete = async () => {
    if (!pendingDelete) return;
    const { ids } = pendingDelete;
    try {
      setDeletingSome(true);
      if (ids.length === 1) {
        await api.deleteGradingRecord(ids[0]);
      } else {
        await api.deleteSelectedGradingRecords(ids);
      }
      if (activeResult && ids.includes(activeResult.id)) {
        setActiveResult(null);
      }
      setSelectedRecordIds([]);
      setPendingDelete(null);
      await loadRecords(selectedAssessmentFilter);
    } catch (err) {
      console.error('Failed to delete records:', err);
      setPendingDelete(null);
      setRecordsError(err.message || 'Could not delete.');
    } finally {
      setDeletingSome(false);
    }
  };

  const filterTitle = assessments.find((a) => a.id === selectedAssessmentFilter)?.title;

  // Rows the teacher sees after the search box and status filter
  const visibleRecords = useMemo(() => {
    const q = query.trim().toLowerCase();
    return records.filter((r) => {
      if (statusFilter === 'review' && !r.requires_teacher_review) return false;
      if (statusFilter === 'verified' && r.requires_teacher_review) return false;
      if (!q) return true;
      return recordName(r).toLowerCase().includes(q) || (r.assessment_title || '').toLowerCase().includes(q);
    });
  }, [records, query, statusFilter]);

  const filterActive = query.trim() !== '' || statusFilter !== 'all';
  const allVisibleSelected = visibleRecords.length > 0 && visibleRecords.every((r) => selectedIdSet.has(r.id));

  // A row hidden by the search box or status filter is never kept selected, so
  // "Delete selected" only ever deletes rows the teacher can see.
  useEffect(() => {
    const visibleIds = new Set(visibleRecords.map((r) => r.id));
    setSelectedRecordIds((prev) => {
      const kept = prev.filter((id) => visibleIds.has(id));
      return kept.length === prev.length ? prev : kept;
    });
  }, [visibleRecords]);

  const handleToggleSelectAll = () => {
    if (allVisibleSelected) {
      setSelectedRecordIds([]);
    } else {
      setSelectedRecordIds(visibleRecords.map((r) => r.id));
    }
  };

  const handleToggleSelectRecord = (id) => {
    setSelectedRecordIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  };

  // Previous / next move through the rows in the list as filtered. Without a client-side
  // filter they also cross into the newer or older page at either end.
  const position = activeResult ? visibleRecords.findIndex((r) => r.id === activeResult.id) : -1;
  const canCrossPages = !filterActive;
  const hasPrev = position > 0 || (canCrossPages && position === 0 && page > 0);
  const hasNext =
    (position >= 0 && position < visibleRecords.length - 1) ||
    (canCrossPages && position >= 0 && position === visibleRecords.length - 1 && page < pageCount - 1);
  const openAt = (i) => {
    if (i >= 0 && i < visibleRecords.length) {
      handleOpenRecord(visibleRecords[i]);
    } else if (canCrossPages && i < 0 && page > 0) {
      pendingEdge.current = { page: page - 1, which: 'last' };
      setPage(page - 1);
    } else if (canCrossPages && i >= visibleRecords.length && page < pageCount - 1) {
      pendingEdge.current = { page: page + 1, which: 'first' };
      setPage(page + 1);
    }
  };

  // Once the page Previous/Next moved to has loaded, open its first or last answer
  useEffect(() => {
    const target = pendingEdge.current;
    if (!target || loadingRecords || loadedPage !== target.page) return;
    pendingEdge.current = null;
    if (visibleRecords.length > 0) {
      handleOpenRecord(target.which === 'first' ? visibleRecords[0] : visibleRecords[visibleRecords.length - 1]);
    }
  }, [loadedPage, loadingRecords, visibleRecords]);

  const pagerLabel = canCrossPages
    ? `${page * PAGE_SIZE + position + 1} of ${totalRecords}`
    : `${position + 1} of ${visibleRecords.length} shown`;

  const reviewCount = records.filter((r) => r.requires_teacher_review).length;

  const renderList = () => (
    <aside className="card list-card" aria-label="Graded answers">
      <div className="list-card-head">
        <div className="flex-between">
          <h2 className="card-title">Graded answers</h2>
          <span className="badge badge-neutral">{totalRecords}</span>
        </div>
        <p className="card-description">
          {reviewCount > 0
            ? `${reviewCount} on this page need${reviewCount === 1 ? 's' : ''} your review`
            : 'Open one to see its marks and feedback'}
        </p>
        <div className="list-tools">
          <SearchInput value={query} onChange={setQuery} placeholder="Search by file or assessment" />
          <div className="list-tools-row">
            <select
              className="form-select"
              aria-label="Assessment"
              value={selectedAssessmentFilter}
              onChange={(e) => {
                setSelectedAssessmentFilter(e.target.value);
                setPage(0);
              }}
            >
              <option value="">All assessments</option>
              {assessments.map((a) => (
                <option key={a.id} value={a.id}>{a.title}</option>
              ))}
            </select>
            <select
              className="form-select"
              aria-label="Status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="all">All statuses</option>
              <option value="review">Needs review</option>
              <option value="verified">Verified</option>
            </select>
          </div>
          {records.length > 0 && (
            <div className="flex-between" style={{ gap: 8, minHeight: 34 }}>
              <label className="row" style={{ gap: 8, fontSize: 13.5, color: 'var(--ink-2)', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={allVisibleSelected}
                  onChange={handleToggleSelectAll}
                  disabled={visibleRecords.length === 0}
                />
                {selectedRecordIds.length > 0 ? `${selectedRecordIds.length} selected` : 'Select all'}
              </label>
              {selectedRecordIds.length > 0 ? (
                <button
                  type="button"
                  className="btn btn-ghost danger btn-sm"
                  onClick={() => setPendingDelete({
                    ids: selectedRecordIds,
                    label: `${selectedRecordIds.length} selected graded ${selectedRecordIds.length === 1 ? 'answer' : 'answers'}`,
                  })}
                  disabled={loadingRecords}
                >
                  <Trash2 size={15} aria-hidden="true" />
                  Delete selected
                </button>
              ) : filterActive ? null : (
                <button
                  type="button"
                  className="btn btn-ghost danger btn-sm"
                  onClick={() => setConfirmBulkDelete(true)}
                  disabled={loadingRecords || records.length === 0}
                >
                  {selectedAssessmentFilter ? 'Delete all for this assessment' : 'Delete all'}
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="list-scroll">
        {recordsError && (
          <div style={{ padding: 6 }}>
            <Alert tone="danger">{recordsError}</Alert>
          </div>
        )}
        {loadingRecords && records.length === 0 ? (
          <LoadingRow>Loading graded answers…</LoadingRow>
        ) : records.length === 0 ? (
          <EmptyState icon={ChartColumn} title="Nothing graded yet">
            {selectedAssessmentFilter
              ? 'No answers have been graded for this assessment.'
              : 'Graded answers appear here, newest first.'}
          </EmptyState>
        ) : visibleRecords.length === 0 ? (
          <p className="muted" style={{ padding: 14, fontSize: 14 }}>No graded answer on this page matches.</p>
        ) : (
          visibleRecords.map((rec) => {
            const pct = percentOf(rec.total_score, rec.max_score);
            const isActive = activeResult?.id === rec.id;
            const band = rec.requires_teacher_review ? 'warn' : 'pass';
            return (
              <div key={rec.id} className={`record-row${isActive ? ' selected' : ''}`}>
                <input
                  type="checkbox"
                  checked={selectedIdSet.has(rec.id)}
                  onChange={() => handleToggleSelectRecord(rec.id)}
                  aria-label={`Select ${recordName(rec)}`}
                />
                <button
                  type="button"
                  className="record-open"
                  onClick={() => handleOpenRecord(rec)}
                  aria-current={isActive ? 'true' : undefined}
                >
                  <span className={`record-status ${band}`} title={rec.requires_teacher_review ? 'Needs review' : 'Verified'}>
                    {openingRecordId === rec.id ? (
                      <RefreshCw size={17} className="spin" aria-hidden="true" />
                    ) : rec.requires_teacher_review ? (
                      <TriangleAlert size={17} aria-label="Needs review" />
                    ) : (
                      <CircleCheck size={17} aria-label="Verified" />
                    )}
                  </span>
                  <span className="record-text">
                    <span className="record-name">{recordName(rec)}</span>
                    <span className="record-meta">
                      {rec.assessment_title}
                      {rec.created_at ? `, ${new Date(rec.created_at).toLocaleDateString()}` : ''}
                      {rec.evaluation_status === 'published' ? ' · Published' : rec.submission_id ? ' · Draft' : ''}
                    </span>
                  </span>
                  <span className={`record-score score-${scoreBand(pct)}`}>
                    {formatMark(rec.total_score)}/{formatMark(rec.max_score)}
                  </span>
                </button>
              </div>
            );
          })
        )}
      </div>

      {totalRecords > PAGE_SIZE && (
        <div className="list-foot">
          <span>{firstShown}–{lastShown} of {totalRecords}</span>
          <div className="row" style={{ gap: 6 }}>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              disabled={loadingRecords || page === 0}
            >
              Newer
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
              disabled={loadingRecords || page >= pageCount - 1}
            >
              Older
            </button>
          </div>
        </div>
      )}
    </aside>
  );

  const renderDetail = () => {
    if (!activeResult) {
      return (
        <section className="card">
          <EmptyState
            icon={FileText}
            title={totalRecords > 0 ? 'Open a graded answer' : 'No results to show'}
          >
            {totalRecords > 0
              ? 'Choose one from the list to see its marks by criterion, the feedback and the passages it was checked against.'
              : 'Grade an answer and its marks by criterion, feedback and reference passages appear here.'}
          </EmptyState>
        </section>
      );
    }

    const studentText = activeResult.student_text;
    const answerOpen = showAnswer && !!studentText;

    return (
      <section className="card detail-card">
        <div className="detail-head">
          <div style={{ minWidth: 0 }}>
            <h2 className="detail-title">{recordName(activeResult)}</h2>
            <p className="detail-sub">
              {activeResult.assessment_title}
              {activeResult.created_at ? `. Graded ${formatDateTime(activeResult.created_at)}` : ''}
            </p>
          </div>
          <div className="row">
            {position >= 0 && (
              <div className="pager">
                <button
                  type="button"
                  className="btn btn-secondary btn-sm btn-icon"
                  onClick={() => openAt(position - 1)}
                  disabled={!hasPrev || !!openingRecordId || loadingRecords}
                  aria-label="Previous answer"
                >
                  <ChevronLeft size={16} aria-hidden="true" />
                </button>
                <span>{pagerLabel}</span>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm btn-icon"
                  onClick={() => openAt(position + 1)}
                  disabled={!hasNext || !!openingRecordId || loadingRecords}
                  aria-label="Next answer"
                >
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              </div>
            )}
            {studentText && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setShowAnswer((v) => !v)}
                aria-pressed={showAnswer}
              >
                {showAnswer ? <EyeOff size={15} aria-hidden="true" /> : <Eye size={15} aria-hidden="true" />}
                {showAnswer ? 'Hide answer' : 'Show answer'}
              </button>
            )}
            <CopyFeedbackButton result={activeResult} />
            {activeResult.id && (
              <button
                type="button"
                className="btn btn-ghost danger btn-sm btn-icon"
                onClick={() => setPendingDelete({ ids: [activeResult.id], label: recordName(activeResult) })}
                aria-label="Delete this graded answer"
                title="Delete"
              >
                <Trash2 size={16} aria-hidden="true" />
              </button>
            )}
          </div>
        </div>

        <div className={answerOpen ? 'with-answer' : undefined}>
          {answerOpen && (
            <div className="answer-pane">
              <h3>Student’s answer</h3>
              <p className="answer-text">{studentText}</p>
            </div>
          )}
          <div className="detail-body">
            <GradeDetail result={activeResult} />
          </div>
        </div>
      </section>
    );
  };

  return (
    <div>
      <PageHeader
        title="Results & review"
        subtitle="Every graded answer with its marks by criterion. Answers flagged for review need a teacher’s check before marks are released."
        actions={
          <>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => loadRecords(selectedAssessmentFilter)}
              disabled={loadingRecords}
            >
              <RefreshCw size={16} className={loadingRecords ? 'spin' : undefined} aria-hidden="true" />
              Refresh
            </button>
            <button type="button" className="btn btn-primary" onClick={onNewEvaluation}>
              <PenLine size={16} aria-hidden="true" />
              Grade an answer
            </button>
          </>
        }
      />

      <div className="split">
        {renderList()}
        {renderDetail()}
      </div>

      {confirmBulkDelete && (
        <ConfirmModal
          title={selectedAssessmentFilter ? 'Delete every graded answer for this assessment?' : 'Delete every graded answer?'}
          confirmText="DELETE"
          confirmLabel={`Delete ${totalRecords} ${totalRecords === 1 ? 'answer' : 'answers'}`}
          busy={bulkDeleting}
          onConfirm={handleBulkDelete}
          onCancel={() => setConfirmBulkDelete(false)}
        >
          <p>
            This permanently deletes{' '}
            <strong>
              {selectedAssessmentFilter
                ? `all ${totalRecords} graded answers for “${filterTitle || 'the selected assessment'}”`
                : `all ${totalRecords} graded answers, for every assessment`}
            </strong>
            . Marks, feedback and the grading record cannot be recovered.
          </p>
        </ConfirmModal>
      )}

      {pendingDelete && (
        <ConfirmModal
          title="Delete graded answers?"
          confirmLabel="Delete"
          busy={deletingSome}
          onConfirm={handlePendingDelete}
          onCancel={() => setPendingDelete(null)}
        >
          <p>
            This permanently deletes <strong>{pendingDelete.label}</strong>, with the marks and feedback.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}
