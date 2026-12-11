import React, { useState, useEffect, useRef } from 'react';
import { BookCopy, FileText, RefreshCw, Trash2, Upload } from 'lucide-react';
import { api, isAbortError } from '../api';
import ConfirmModal from './ConfirmModal';
import {
  Alert,
  CardHeader,
  EmptyState,
  FileDropzone,
  LoadingRow,
  PageHeader,
  StageText,
  StatusBadge,
  formatDateTime,
  formatFileSize,
} from './ui';

const DOC_TYPES = [
  ['textbook', 'Textbook'],
  ['lecture_notes', 'Lecture notes'],
  ['reference_book', 'Reference book'],
  ['research_paper', 'Research paper'],
  ['syllabus', 'Syllabus'],
  ['other', 'Other material'],
];
const DOC_TYPE_LABEL = Object.fromEntries(DOC_TYPES);

export default function ReferenceMaterials() {
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadStage, setUploadStage] = useState(''); // 'uploading', 'extracting_and_indexing', 'complete'
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);

  // Form states
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState('');
  const [docType, setDocType] = useState('textbook');

  // Deletion modal / confirmation state
  const [docToDelete, setDocToDelete] = useState(null);
  const [deleting, setDeleting] = useState(false);

  const documentsRequest = useRef(null);

  // A newer load cancels the previous one; the last one is cancelled when the section closes
  const fetchDocuments = async () => {
    documentsRequest.current?.abort();
    const controller = new AbortController();
    documentsRequest.current = controller;
    try {
      setLoading(true);
      const res = await api.getDocuments(controller.signal);
      setDocuments(res.documents || []);
      setError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err.message);
    } finally {
      if (documentsRequest.current === controller) {
        documentsRequest.current = null;
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    fetchDocuments();
    return () => documentsRequest.current?.abort();
  }, []);

  const handleFileChange = (selected) => {
    if (selected) {
      setFile(selected);
      if (!title) {
        // Auto-suggest title from filename without extension
        const cleanName = selected.name.replace(/\.[^/.]+$/, '').replace(/[_.-]+/g, ' ');
        setTitle(cleanName);
      }
    }
  };

  const handleUpload = async (e) => {
    e.preventDefault();
    if (!file) {
      setError('Choose a file to upload.');
      return;
    }
    if (!title.trim()) {
      setError('Give the document a title.');
      return;
    }

    try {
      setUploading(true);
      setError(null);
      setSuccessMsg(null);
      setUploadStage('Uploading…');

      // Trigger upload & indexing pipeline
      setUploadStage('Reading the text, removing personal details and indexing it…');
      const result = await api.uploadDocument(file, title.trim(), docType);

      setUploadStage('Indexed.');
      setSuccessMsg(`"${result.title}" is indexed: ${result.total_chunks} passages are ready to use in grading.`);

      // Reset form
      setFile(null);
      setTitle('');
      setDocType('textbook');
      if (document.getElementById('doc-file-input')) {
        document.getElementById('doc-file-input').value = '';
      }

      // Refresh list
      await fetchDocuments();
    } catch (err) {
      setError(err.message || 'Failed to upload and index document.');
    } finally {
      setUploading(false);
      setUploadStage('');
    }
  };

  const confirmDelete = async () => {
    if (!docToDelete) return;
    try {
      setDeleting(true);
      await api.deleteDocument(docToDelete.id);
      setSuccessMsg(`"${docToDelete.title}" and its indexed passages were deleted.`);
      setDocToDelete(null);
      await fetchDocuments();
    } catch (err) {
      // close the dialog so the error alert under it can be read
      setDocToDelete(null);
      setError(err.message || 'Failed to delete document.');
    } finally {
      setDeleting(false);
    }
  };

  const readyCount = documents.filter((d) => d.status === 'ready').length;

  return (
    <div>
      <PageHeader
        title="Reference materials"
        subtitle="Textbooks, lecture notes and syllabi that grading checks answers against. Each mark cites the passages it used."
        actions={
          <button type="button" className="btn btn-secondary" onClick={fetchDocuments} disabled={loading}>
            <RefreshCw size={16} className={loading ? 'spin' : undefined} aria-hidden="true" />
            {loading ? 'Refreshing…' : 'Refresh'}
          </button>
        }
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {successMsg && <Alert tone="success">{successMsg}</Alert>}

      <section className="card">
        <CardHeader
          title="Upload material"
          description="PDF, Word or text files. Personal details such as emails and phone numbers are removed before indexing."
        />
        <form onSubmit={handleUpload}>
          <div className="grid-2" style={{ alignItems: 'start' }}>
            <FileDropzone
              id="doc-file-input"
              accept=".pdf,.docx,.txt,.md"
              file={file}
              onFile={handleFileChange}
              disabled={uploading}
              title="Drop a file here or browse"
              hint="PDF, DOCX, TXT or Markdown"
            />

            <div>
              <div className="form-group">
                <label className="form-label" htmlFor="doc-title-input">Title</label>
                <input
                  id="doc-title-input"
                  type="text"
                  className="form-input"
                  placeholder="e.g. Speech and Language Processing (Jurafsky & Martin)"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  disabled={uploading}
                />
              </div>
              <div className="form-group" style={{ marginBottom: 0 }}>
                <label className="form-label" htmlFor="doc-type-select">Type</label>
                <select
                  id="doc-type-select"
                  className="form-select"
                  value={docType}
                  onChange={(e) => setDocType(e.target.value)}
                  disabled={uploading}
                >
                  {DOC_TYPES.map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          <div className="submit-row">
            <button type="submit" className="btn btn-primary" disabled={uploading || !file || !title.trim()}>
              {uploading ? <span className="spinner" aria-hidden="true" /> : <Upload size={16} aria-hidden="true" />}
              {uploading ? 'Uploading…' : 'Upload and index'}
            </button>
            <StageText>{uploadStage}</StageText>
          </div>
        </form>
      </section>

      <section className="card">
        <CardHeader
          title={`Indexed documents (${documents.length})`}
          description={documents.length > 0 ? `${readyCount} ready to use in grading.` : undefined}
        />

        {documents.length === 0 && loading ? (
          <LoadingRow>Loading documents…</LoadingRow>
        ) : documents.length === 0 ? (
          <EmptyState icon={BookCopy} title="No reference material yet">
            Upload a textbook or lecture notes above. Grading uses them to check answers and to cite passages.
          </EmptyState>
        ) : (
          <div className="table-container">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Document</th>
                  <th>Type</th>
                  <th>Pages</th>
                  <th>Passages</th>
                  <th>Status</th>
                  <th>Added</th>
                  <th><span className="visually-hidden">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {documents.map((doc) => (
                  <tr key={doc.id}>
                    <td>
                      <div className="cell-title">
                        <span className="file-icon" aria-hidden="true"><FileText size={18} /></span>
                        <div style={{ minWidth: 0 }}>
                          <strong>{doc.title}</strong>
                          <div className="cell-sub">{doc.filename}, {formatFileSize(doc.file_size)}</div>
                        </div>
                      </div>
                    </td>
                    <td>{DOC_TYPE_LABEL[doc.doc_type] || doc.doc_type.replace(/_/g, ' ')}</td>
                    <td>{doc.total_pages !== null ? doc.total_pages : '–'}</td>
                    <td>{doc.total_chunks}</td>
                    <td>
                      <StatusBadge status={doc.status} />
                      {doc.error_message && (
                        <div className="cell-sub" style={{ color: 'var(--fail)', marginTop: 4 }}>{doc.error_message}</div>
                      )}
                    </td>
                    <td className="cell-sub" style={{ whiteSpace: 'nowrap' }}>{formatDateTime(doc.created_at)}</td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        type="button"
                        className="btn btn-ghost danger btn-sm btn-icon"
                        onClick={() => setDocToDelete(doc)}
                        aria-label={`Delete ${doc.title}`}
                        title="Delete"
                      >
                        <Trash2 size={16} aria-hidden="true" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {docToDelete && (
        <ConfirmModal
          title="Delete this document?"
          confirmLabel="Delete document"
          busy={deleting}
          onConfirm={confirmDelete}
          onCancel={() => setDocToDelete(null)}
        >
          <p>
            <strong>{docToDelete.title}</strong> and its {docToDelete.total_chunks} indexed passages will be removed.
            Grading will no longer cite it.
          </p>
        </ConfirmModal>
      )}
    </div>
  );
}
