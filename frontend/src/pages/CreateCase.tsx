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
  const [manual, setManual] = useState(true);
  const [quick, setQuick] = useState(true);
  const [raw, setRaw] = useState('');
  const [form, setForm] = useState<FormState>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function guidedReview() {
    setBusy(true);
    setError('');
    let draftId = '';
    try {
      const limit = 'p95 latency < 200 ms';
      const draft = await apiClient.createCase({
        title: 'Guided review · Redis or index', problem: 'Slow catalog search',
        current_system: 'Direct database lookup', proposed_decision: 'Add Redis caching',
        workload: '500 RPS', claims: [limit], alternatives: ['Index only'],
        hard_requirements: [limit, 'Staleness <= 0 ms', 'Operational steps <= 6'],
      });
      draftId = draft.case_id;
      const measured = {origin:'measurement', workload:'500 RPS', units:'ms', environment:'lab',
        observed_at:'2025-12-01', time_window:'30 min', methodology:'Fixed catalog replay'};
      const sources: [string, string, object][] = [
        ['baseline', 'Current | p95 latency = 340 ms', {...measured, percentile:'p95'}],
        ['redis', 'p95 latency = 90 ms', {...measured, workload:'50 RPS', percentile:'p95'}],
        ['operations', 'Operational steps = 5\nIndex only | Operational steps = 2', {origin:'file'}],
        ['index-speed', 'Index only | p95 latency = 160 ms', {...measured, percentile:'p95'}],
        ['index-freshness', 'Index only | Staleness = 0 ms', measured],
      ];
      for (const [name, text, meta] of sources) {
        const file = new File([text], name + '.txt', {type:'text/plain'});
        const preview = await apiClient.uploadDocument(draftId, file, meta);
        await apiClient.uploadDocument(draftId, file, meta, preview);
      }
      navigate('/cases/' + draftId);
    } catch {
      setError(draftId ? 'Sample partially saved. Open it in the portfolio to check sources.' : 'Sample unavailable.');
    } finally { setBusy(false); }
  }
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
    <p className="text-sm text-slate-300">Set a target such as p95 latency below 150 ms. In the draft, choose “Use this target as a claim” once. Put non-negotiable limits in Hard requirements. Add actual observations as evidence in the draft. Leave unknowns blank.</p>
    <details className="space-y-2 rounded-xl border border-slate-700 p-4 text-sm text-slate-300">
      <summary className="cursor-pointer font-semibold text-indigo-200">How to review a decision and protect your data</summary>
      <p>Use synthetic data. Drafts and uploads go to the application server. On a local demo, anyone with access acts as the same reviewer.</p>
      <p>Add measurements, include the relevant excerpts and confirm. Open the decision to see the winner or the reason to wait. Follow its evidence link or inspect the graph.</p>
      <p>What changed simulates one change locally. Adopting it creates a draft. New proof needs an approved measurement.</p>
      <p>Ordinary reviews make no model calls. An optional live challenge can send the displayed inputs and selected line to the named provider once. Demo advice is simulated. You decide whether to act on it.</p>
      <p>Record your decision separately. Download the Markdown record and open it in a text editor. Run history reopens the saved review.</p>
    </details>
    <button type="button" className="text-sm text-indigo-300 underline" disabled={busy} onClick={guidedReview}>
      Create guided Redis and index draft with five synthetic sources
    </button>
    <div className="flex flex-wrap gap-2">
      <button aria-pressed={quick} className={quick ? actionStyle : 'rounded-lg bg-slate-800 px-5 py-2 text-sm'}
        onClick={() => {setManual(true); setQuick(true);}}>Quick start</button>{['Narrative', 'Structured fields'].map((mode, i) =>
      <button key={mode} className={!quick && manual === !!i ? actionStyle : 'rounded-lg bg-slate-800 px-5 text-sm'}
        aria-pressed={!quick && manual === !!i} onClick={() => {setQuick(false); setManual(!!i);}}>{mode}</button>)}</div>
    <form onSubmit={submit} className="space-y-5 rounded-2xl border border-slate-800 bg-slate-900 p-6">
      {manual ? <DraftFields compact={quick} form={form} change={setForm}/> : <>
        <label className="text-sm">Decision notes
          <textarea className={inputStyle} rows={13} required value={raw} placeholder={example} onChange={e => setRaw(e.target.value)}/>
        </label>
        <div className="flex flex-wrap justify-between gap-3 text-sm text-slate-400">
          <span>Check suggested fields and unresolved phrases. Narrative text alone proves nothing. Use the guided example for a measured comparison.</span>
          <button type="button" className="text-indigo-300" onClick={() => setRaw(example)}>Use sample</button>
        </div>
      </>}
      {error && <p className="text-rose-300" role="alert">{error}</p>}
      <button className={actionStyle} disabled={busy}>{busy ? 'Saving…' : 'Open draft for review'}</button>
    </form>
  </main>;
}
