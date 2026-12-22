import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiClient } from '../api/client';
import { DraftFields, FormState, toDraft, actionStyle, inputStyle } from '../components/DraftFields';

const example = `System: Checkout API on PostgreSQL
Symptom: Peak checkout latency is 450 ms at p95
Proposed change: Cache catalog lookups
Workload: 300 requests per second
Target metric: p95 below 200
Units: ms
Hard requirements: Monthly spend below $100
Requirements: Reduce repeated lookups
Constraints: No cached payment data
Claim: Caching will shorten checkout latency
Evidence: A local trace showed repeated product queries.
Alternatives: Add a database index
Gaps: No peak load comparison yet`;

export function CreateCase() {
  const navigate = useNavigate();
  const [manual, setManual] = useState(false);
  const [raw, setRaw] = useState('');
  const [form, setForm] = useState<FormState>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      const item = await apiClient.createCase(manual ? toDraft(form) : { raw_text: raw });
      navigate('/cases/' + item.case_id);
    } catch (e: any) {
      setError(String(e.response?.data?.detail || 'Could not create the draft.'));
    } finally { setBusy(false); }
  };
  return <main className="mx-auto max-w-4xl space-y-6 px-5 py-10">
    <p className="text-xs uppercase tracking-widest text-indigo-300">Technical decision review</p>
    <h1 className="text-3xl font-bold">What change are you considering?</h1>
    <p className="text-sm text-slate-400">Start a local draft. You can correct the details, add evidence and choose what the court may examine before starting a trial.</p>
    <div className="flex gap-2">{['Narrative', 'Structured fields'].map((mode, i) =>
      <button key={mode} className={manual === !!i ? actionStyle : 'rounded-lg bg-slate-800 px-5 text-sm'}
        aria-pressed={manual === !!i} onClick={() => setManual(!!i)}>{mode}</button>)}</div>
    <form onSubmit={submit} className="space-y-5 rounded-2xl border border-slate-800 bg-slate-900 p-6">
      {manual ? <DraftFields form={form} change={setForm}/> : <>
        <label className="text-sm">Decision notes
          <textarea className={inputStyle} rows={13} required value={raw} placeholder={example} onChange={e => setRaw(e.target.value)}/>
        </label>
        <div className="flex flex-wrap justify-between gap-3 text-sm text-slate-400">
          <span>Use labels for precise extraction. Plain prose becomes a suggestion.</span>
          <button type="button" className="text-indigo-300" onClick={() => setRaw(example)}>Use sample</button>
        </div>
      </>}
      {error && <p className="text-rose-300" role="alert">{error}</p>}
      <button className={actionStyle} disabled={busy}>{busy ? 'Saving…' : 'Open draft for review'}</button>
    </form>
  </main>;
}
