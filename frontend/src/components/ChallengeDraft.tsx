import React, {useRef, useState} from 'react';
import {apiClient} from '../api/client';
import {ChallengeTarget, ProviderScope, Trial} from '../types';
import {actionStyle, inputStyle} from './DraftFields';

interface Props {
  trial: Trial;
  scope: ProviderScope;
  targets: ChallengeTarget[];
  onRun: (version: number) => Promise<void>;
}

export function ChallengeDraft({trial, scope, targets, onRun}: Props) {
  const [open, setOpen] = useState(false);
  const [id, select] = useState('');
  const [group, describe] = useState('');
  const [line, pick] = useState('');
  const [approved, approve] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const sending = useRef(false);
  if (!targets.length) return <p>No open dependency or reasoning claim to challenge.</p>;
  if (!open) return <button className="underline" onClick={() => setOpen(true)}>Choose an optional challenge</button>;
  const target = targets.find(t => t.id === id);
  const lines = trial.input.evidence.flatMap(e => {
    const {snapshot, line_start, line_end} = e.metadata;
    if (!snapshot || !trial.input.included_evidence_ids.includes(e.evidence_id)) return [];
    return e.content.split(/\r?\n/).map((quote, i) => ({
      quote, line: (line_start || 1) + i, snapshot, evidence_id: e.evidence_id,
    })).filter(row => row.quote.trim() && row.quote.length <= 1200 && row.line <= line_end);
  });
  const selected = line && line !== 'missing' ? lines[Number(line)] : undefined;
  const live = scope.mode === 'LIVE';
  const ready = target && group.trim() && (selected || line === 'missing');
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!target || !ready || !approved || sending.current) return;
    sending.current = true;
    setBusy(true);
    setError('');
    try {
      const saved = await apiClient.confirm(trial.case_id, {
        version:trial.version, review_mode:'challenge', provider_scope:scope, allow_live:live,
        included_evidence_ids:trial.input.included_evidence_ids,
        challenge:{baseline:trial.run_id, kind:target.kind, target_id:id, cohort:group.trim(), confirmed:true,
          source:selected ? {evidence_id:selected.evidence_id, snapshot:selected.snapshot, line:selected.line} : null,
          missing:line === 'missing'},
      });
      await onRun(saved.version);
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not confirm. Check the group and source, then refresh the review.');
    } finally {
      approve(false);
      setBusy(false);
      sending.current = false;
    }
  }
  return <form className="min-w-0 rounded-xl border border-indigo-400/50 bg-slate-950 p-4 text-slate-200" onSubmit={submit}>
    <fieldset disabled={busy} className="min-w-0 space-y-3" onChange={() => setError('')}>
      <legend className="font-semibold">{live ? 'Optional provider challenge' : 'Simulated specialist example · local fixture'} · v{trial.version}</legend>
      <p>{scope.provider} / {scope.model} · {scope.destination} · {live ? 'At most one request' : '0 external attempts'}. No retries or fallback.</p>
      <p>Advice only. This cannot verify a claim or authorize a change.</p>
      <label className="block">Challenge target
        <select required autoFocus className={inputStyle} value={id} onChange={e => {select(e.target.value); pick(''); approve(false);}}>
          <option value="">Choose one target</option>
          {targets.map(t => <option key={t.id} value={t.id}>{t.kind} · {t.statement}</option>)}
        </select>
      </label>
      <label className="block">Affected group or conditions
        <input className={inputStyle} required maxLength={160} value={group} onChange={e => {describe(e.target.value); approve(false);}}/>
      </label>
      <label className="block">Approved evidence line
        <select className={inputStyle} required value={line} onChange={e => {pick(e.target.value); approve(false);}}>
          <option value="">Choose a line or declare missing evidence</option>
          <option value="missing">No matching evidence</option>
          {lines.map((s,i) => <option key={i} value={i}>{s.evidence_id} · line {s.line} · {s.quote.slice(0,100)}</option>)}
        </select>
      </label>
      {target && <div className="space-y-1 rounded-lg bg-slate-900 p-3 [overflow-wrap:anywhere]">
        <strong>{target.kind === 'dependency' ? 'Assumption auditor' : 'Logic analyst'} · {target.kind} · {id}</strong>
        <p>{target.statement}</p>
        <p>Group · {group.trim() || 'Choose a group'} · Workload · {trial.input.workload || 'Unknown'}</p>
        {selected ? <p className="whitespace-pre-wrap">{selected.evidence_id} · line {selected.line} · {selected.quote}</p>
          : <p>{line === 'missing' ? 'Evidence missing' : 'Choose evidence above'}</p>}
      </div>}
      <label className="flex items-start gap-2"><input type="checkbox" required disabled={!ready} checked={approved}
        onChange={e => approve(e.target.checked)}/>I approve these inputs for this {live ? 'one request' : 'simulation'} only.</label>
      {error && <p role="alert" className="text-amber-200">{error}</p>}
      <div className="flex flex-wrap gap-4">
        <button className={actionStyle} disabled={!approved || !ready}>Run one challenge</button>
        <button type="button" className="underline" onClick={() => {
          approve(false); pick(''); select(''); describe(''); setOpen(false); setError('');
        }}>Cancel challenge</button>
      </div>
    </fieldset>
  </form>;
}
