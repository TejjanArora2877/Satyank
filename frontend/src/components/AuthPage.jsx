import React, { useState } from 'react';
import { ArrowLeft, GraduationCap, ShieldCheck, UserRoundCheck } from 'lucide-react';
import { api } from '../api';
import BrandLogo from './BrandLogo';

export default function AuthPage({ onAuthenticated }) {
  const [selectedRole, setSelectedRole] = useState(null);
  const [mode, setMode] = useState('login');
  const [form, setForm] = useState({ full_name: '', email: '', password: '', confirm_password: '', role: 'student' });
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const set = (key, value) => setForm((old) => ({ ...old, [key]: value }));

  const chooseRole = (role) => {
    setSelectedRole(role);
    setForm((old) => ({ ...old, role }));
    setMode('login');
    setError('');
  };

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    setLoading(true);
    try {
      if (mode === 'register') {
        await api.register({ ...form, role: selectedRole || form.role });
        setMode('login');
        setError('Registration successful. Please sign in.');
      } else {
        const data = await api.login({ email: form.email, password: form.password });
        if (selectedRole && data.user.role !== selectedRole) {
          setError(`This account is registered as ${data.user.role}, not ${selectedRole}.`);
          await api.logout().catch(() => {});
          return;
        }
        onAuthenticated(data.user);
      }
    } catch (err) {
      setError(err.message || 'Authentication failed');
    } finally {
      setLoading(false);
    }
  };

  if (!selectedRole) {
    return (
      <main className="auth-page auth-landing">
        <section className="auth-shell">
          <header className="auth-brand-header">
            <BrandLogo />
            <p>Explainable RAG-based answer evaluation</p>
          </header>

          <div className="role-heading">
            <span className="role-heading-kicker">Welcome to SATYANK</span>
            <h1>Choose how you want to continue</h1>
            <p>Sign in to manage assessments or submit and review your answers.</p>
          </div>

          <div className="role-grid">
            <button type="button" className="role-card role-card-teacher" onClick={() => chooseRole('teacher')}>
              <span className="role-card-icon"><ShieldCheck size={30} aria-hidden="true" /></span>
              <div className="role-card-copy">
                <span className="role-card-label">Faculty workspace</span>
                <h2>Faculty / Teacher</h2>
                <p>Create assessments, collect submissions, grade answers, and publish results.</p>
              </div>
              <span className="role-card-action">Continue as Teacher <span aria-hidden="true">→</span></span>
            </button>

            <button type="button" className="role-card role-card-student" onClick={() => chooseRole('student')}>
              <span className="role-card-icon"><GraduationCap size={32} aria-hidden="true" /></span>
              <div className="role-card-copy">
                <span className="role-card-label">Student workspace</span>
                <h2>Student</h2>
                <p>View assignments, submit answers, and access released feedback and marks.</p>
              </div>
              <span className="role-card-action">Continue as Student <span aria-hidden="true">→</span></span>
            </button>
          </div>

          <footer className="auth-footer"><UserRoundCheck size={15} aria-hidden="true" /> Secure role-based access</footer>
        </section>
      </main>
    );
  }

  const roleLabel = selectedRole === 'teacher' ? 'Teacher' : 'Student';

  return (
    <main className="auth-page auth-login-page">
      <section className="auth-login-shell">
        <div className="auth-login-panel">
          <BrandLogo />
          <span className={`login-role-badge ${selectedRole}`}>{roleLabel} login</span>
          <h1>{mode === 'login' ? `Welcome back` : `Create ${roleLabel.toLowerCase()} account`}</h1>
          <p>{mode === 'login' ? `Sign in to your ${roleLabel.toLowerCase()} workspace.` : 'Create a secure SATYANK account.'}</p>

          <button type="button" className="auth-back" onClick={() => { setSelectedRole(null); setError(''); }}>
            <ArrowLeft size={16} aria-hidden="true" /> Change login type
          </button>

          <form className="auth-form" onSubmit={submit}>
            {mode === 'register' && (
              <label className="auth-field">
                <span>Full name</span>
                <input value={form.full_name} onChange={(e) => set('full_name', e.target.value)} placeholder="Enter your full name" required />
              </label>
            )}
            <label className="auth-field">
              <span>Email address</span>
              <input type="email" value={form.email} onChange={(e) => set('email', e.target.value)} placeholder="name@example.com" autoComplete="email" required />
            </label>
            <label className="auth-field">
              <span>Password</span>
              <input type="password" value={form.password} onChange={(e) => set('password', e.target.value)} placeholder="Enter password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} required />
            </label>
            {mode === 'register' && (
              <label className="auth-field">
                <span>Confirm password</span>
                <input type="password" value={form.confirm_password} onChange={(e) => set('confirm_password', e.target.value)} placeholder="Re-enter password" autoComplete="new-password" required />
              </label>
            )}

            {error && <div className={`auth-error ${error.startsWith('Registration successful') ? 'auth-success' : ''}`}>{error}</div>}

            <button className="auth-submit" type="submit" disabled={loading}>
              {loading ? 'Please wait…' : mode === 'login' ? `Sign in as ${roleLabel}` : 'Create account'}
            </button>
          </form>

          <button className="auth-switch" type="button" onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setError(''); }}>
            {mode === 'login' ? `New to SATYANK? Create ${roleLabel.toLowerCase()} account` : 'Already have an account? Sign in'}
          </button>
        </div>
      </section>
    </main>
  );
}
