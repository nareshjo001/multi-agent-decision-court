import React, { useState } from 'react';
import {actionStyle, inputStyle} from './DraftFields';
import { ChallengeDraft } from './ChallengeDraft';
import { VerdictData, VerdictStatus, Trial, ProviderScope } from '../types';
import {
  Gavel,
  ShieldCheck,
  ShieldAlert,
  AlertTriangle,
  FileCheck,
  CheckCircle2,
  XCircle,
  Edit3,
  HelpCircle,
  TrendingUp,
  ArrowRight,
} from 'lucide-react';
import { apiClient } from '../api/client';

import { Assignment } from './Access';
import { secureOrigin } from '../api/client';
import { observations, readingLabel, recordedMode, ReviewTrace } from './ReviewTrace';

const historical: Record<string, string> = {
  VALID: 'Valid', PARTIALLY_VALID: 'Partially valid', INVALID: 'Invalid',
  INSUFFICIENT_EVIDENCE: 'Insufficient evidence', INCONCLUSIVE: 'Inconclusive',
  HIGH_RISK: 'High risk', REQUIRES_HUMAN_REVIEW: 'Requires human review',
};

interface VerdictDashboardProps {
  record?: string;
  trial?: Trial;
  canReview?: boolean;
  onInspect?: (id: string) => void;
  challengeScope?: ProviderScope;
  onChallenge?: (version: number) => Promise<void>;
  onScenario?: () => void;
  onEvidence?: (target: string, id: string, line: number, snapshot?: string) => void;
  caseId: string;
  verdict: VerdictData | null;
  onReviewSubmitted: () => void;
}

export const VerdictDashboard: React.FC<VerdictDashboardProps> = ({
  caseId, trial, canReview, onInspect, challengeScope, onChallenge, onScenario, onEvidence,
  record,
  verdict,
  onReviewSubmitted,
}) => {
  const [reviewAction, setReviewAction] = useState<'' | 'ACCEPT' | 'MODIFY' | 'REJECT'>('');
  const [adviceDecision, setAdviceDecision] = useState('');
  const [reviewNotes, setReviewNotes] = useState('');
  const [overrideReason, setOverrideReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const override = reviewAction === 'MODIFY' || reviewAction === 'REJECT';

  if (!verdict) {
    return (
      <div className="bg-slate-900/40 border border-slate-800 rounded-2xl p-16 text-center text-slate-500">
        <Gavel className="w-12 h-12 mx-auto mb-3 opacity-30" />
        <h3 className="text-base font-medium text-slate-400">No Verdict Available Yet</h3>
        <p className="text-xs text-slate-500 mt-1">
          Open Review progress to check the status or start a confirmed review.
        </p>
      </div>
    );
  }

  if (!verdict.decision_correctness || !verdict.decision_justification) {
    return <section className="space-y-3 rounded-xl border border-slate-700 p-6">
      <h2 className="text-xl font-semibold">Historical verdict · {historical[verdict.verdict] ?? verdict.verdict}</h2>
      <p>{verdict.summary_verdict_rationale || 'No detailed assessment was saved for this version.'}</p>
      {record && <pre className="whitespace-pre-wrap">{record}</pre>}
    </section>;
  }

  const getVerdictStyle = (status: VerdictStatus) => {
    switch (status) {
      case 'JUSTIFIED':
      case 'VALID':
        return 'bg-emerald-500/20 border-emerald-500 text-emerald-300';
      case 'CONDITIONALLY_JUSTIFIED':
      case 'SIMPLER_ALTERNATIVE':
      case 'PARTIALLY_VALID':
        return 'bg-blue-500/20 border-blue-500 text-blue-300';
      case 'NOT_JUSTIFIED':
      case 'INVALID':
        return 'bg-red-500/20 border-red-500 text-red-300';
      case 'HIGH_RISK':
        return 'bg-amber-500/20 border-amber-500 text-amber-300';
      case 'INSUFFICIENT_EVIDENCE':
      case 'INCONCLUSIVE':
      case 'REQUIRES_HUMAN_REVIEW':
      default:
        return 'bg-purple-500/20 border-purple-500 text-purple-300';
    }
  };

  const r = verdict.review;
  const note = r?.challenge;
  const rejected = verdict.verdict === 'NOT_JUSTIFIED';
  const winner = r?.selected_option || 'Proposal';
  const measured = r?.checks.flatMap(row => row.conflict ? [] : row.citations
    .filter(c => c.option === winner && c.location.quote_line && (rejected ? row.hard && !c.meets : c.meets))
    .map(ref => ({row, ref}))) ?? [];
  const scope = r?.checks.flatMap(row => (row.context ?? [])
    .filter(n => n.purpose && (!n.option || n.option === winner ||
      (n.purpose === 'excluded' && n.option === 'Proposal')))
    .map(n => ({row, n}))).filter(({n}, i, all) =>
      all.findIndex(s => s.n.evidence_id === n.evidence_id && s.n.line === n.line && s.n.snapshot === n.snapshot &&
        s.n.purpose === n.purpose && s.n.reason === n.reason) === i) ?? [];
  const hold = verdict.verdict === 'INSUFFICIENT_EVIDENCE';
  const decisive = hold && scope.length ? undefined : measured.find(m => m.row.kind === 'claim') ?? measured[0];
  const readable = (text: string) => text.replace(/\bE-DOC-[a-f0-9]{32}\b/g, 'The excerpt');
  const explanation = r?.explanation_label || (verdict.verdict === 'JUSTIFIED' ? 'Supporting evidence' : 'Review context');
  const objection = r?.objection?.replace(decisive?.ref.reason || '', '').trim() || r?.objection;
  const issue = r?.explanation_target ?? scope.find(s => s.n.reason === r?.objection)?.row.target_id;
  const disputed = !r?.selected_option && issue ? r?.disputes?.find(d => d.target_id === issue) : undefined;
  const advice = Object.entries(r?.tasks || {}).filter(([role]) =>
    ['assumption_auditor','logic_analyst','theory_analyst','judge','sensitivity'].includes(role));
  const unavailable = advice.some(([,task]) => ['blocked','failed'].includes(task.status));
  const completed = advice.some(([,task]) => task.status === 'complete');
  const hasSuggestions = !!(r?.opinions?.length || r?.suggestions?.length || r?.proposed_verdict);
  const subject = trial?.input.proposed_decision || 'Proposal not recorded';
  const followUp = r?.selected_option || subject;
  const missing = [!reviewAction && 'Choose a decision', !reviewNotes.trim() && 'Enter review notes',
    override && !overrideReason.trim() && 'Explain the override'].filter(Boolean);
  const handleReview = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!verdict || !trial || !canReview || !reviewAction || !reviewNotes.trim() ||
        (override && !overrideReason.trim())) return;
    setSubmitting(true);
    setError('');
    try {
      await apiClient.submitReview(caseId, {
        run_id: trial.run_id, version: trial.version, verdict_id: verdict.verdict_id,
        action: reviewAction, notes: adviceDecision ? reviewNotes + '\nOptional advice — ' + adviceDecision : reviewNotes, override_reason: override ? overrideReason : undefined,
      });
      onReviewSubmitted();
    } catch {
      setError('Could not record the decision. Reload the current trial and check whether it has changed.');
    } finally { setSubmitting(false); }
  };

  return (
    <div className="space-y-6">
      {/* Recommendation and immutable trial record */}
      <div className={`p-4 sm:p-6 [overflow-wrap:anywhere] rounded-2xl border-2 ${getVerdictStyle(verdict.verdict)} shadow-xl`}>
        <div className="flex flex-col md:flex-row items-start md:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-wider mb-2 opacity-80">
              <Gavel className="w-4 h-4" />
              {verdict.review ? 'Recommendation from selected evidence' : 'Historical verdict · original assessment'}
            </div>
            <h2 className="text-3xl font-extrabold tracking-tight">{verdict.review?.label ?? historical[verdict.verdict] ?? verdict.verdict}</h2>
            <p className="text-sm mt-2 opacity-90 max-w-3xl leading-relaxed">
              {readable(verdict.summary_verdict_rationale)}
            </p>
            {verdict.review && <div className="mt-4 space-y-2 break-words text-sm">
              {r?.investigation && <div className="rounded-lg border border-indigo-300/40 bg-indigo-950/50 p-4">
                <strong>Next investigation</strong><p className="mt-1">{r.investigation.summary}</p>
              </div>}
              {r?.comparison_table && <details className="rounded-lg bg-black/20 p-3">
                <summary className="cursor-pointer font-semibold">Compare all options against the requirements</summary>
                <div className="grid gap-4 py-3 md:grid-cols-2">
                  {r.comparison_table.map(entry => <div className="space-y-2" key={entry.option}>
                    <strong>{r.options?.find(o => o.option === entry.option)?.title || entry.option}</strong>
                    {entry.cells.map(c => <div key={c.target_id}>
                      {c.hard ? 'Required' : 'Preferred'} · {c.label}
                      <p className="text-indigo-100">{[c.status, ...c.values, c.judgment].filter(Boolean).join(' · ')}</p>
                    </div>)}
                  </div>)}
                </div>
              </details>}
              {r?.questions?.map(question => <p key={question}>Open question · {question}</p>)}
              {hold && <p>No option selected. Resolve the open questions before approval.</p>}
              {rejected && <p>Proposal rejected. No replacement selected.</p>}
              {r?.selected_option && <p>Selected option · {r.selected_option}</p>}
              {r && <div className="space-y-1 rounded-lg bg-black/20 p-3">
                <strong>Comparison · {subject}</strong>
                {scope.filter(({n}) => n.purpose === 'excluded' && n.option === 'Proposal').map(({n}, i) =>
                  <p className="text-amber-200" key={i}>Proposal · excluded · {n.quote} · {n.reason}</p>)}
                {observations(r).map(({ref, roles}, i) => <p key={i}>
                  {readingLabel(ref)} {ref.location.workload && ' · ' + ref.location.workload}
                  {' · '}{[...new Set(roles.map(({row, result}) => result + ' ' + row.label + (row.conflict ? ' (conflict)' : '')))].join(' / ')}
                </p>)}
              </div>}
              {decisive && <div className="rounded-lg bg-black/20 p-3">
                <strong>{['JUSTIFIED','SIMPLER_ALTERNATIVE','CONDITIONALLY_JUSTIFIED','NOT_JUSTIFIED'].includes(verdict.verdict)
                  ? 'Decision evidence' : 'Verified reading'}</strong> · {decisive.row.label}
                <p>{decisive.ref.option || 'Option unknown'} · {decisive.ref.location.path || 'Saved excerpt'} · line {decisive.ref.location.quote_line}</p>
                {onEvidence && <button className="mt-2 text-left underline" onClick={() => onEvidence(
                  decisive.row.target_id, decisive.ref.evidence_id, Number(decisive.ref.location.quote_line), decisive.ref.snapshot)}>
                  View evidence · line {decisive.ref.location.quote_line}</button>}
                {onInspect && <button className="ml-3 underline" onClick={() => onInspect(decisive.row.target_id)}>Trace in graph</button>}
              </div>}
              {objection && objection !== verdict.summary_verdict_rationale &&
                <p><strong>{explanation}</strong> · {followUp} · {readable(objection)}</p>}
              {disputed?.response && disputed.response !== verdict.summary_verdict_rationale &&
                !(decisive && disputed.response.startsWith(decisive.ref.reason)) &&
                <p><strong>Response</strong> · {subject} · {readable(disputed.response)}</p>}
              {!!scope.length && <div className="rounded-lg bg-black/20 p-3">
                <strong>Limits of the evidence</strong>
                {scope.map(({row,n}, i) => <div key={i} className="mt-2">
                  {n.reason !== r?.objection && scope.findIndex(s => s.n.reason === n.reason) === i &&
                    <p>{n.reason}</p>}
                  <button className="text-left underline" onClick={() => onEvidence?.(
                    row.target_id, n.evidence_id, n.line, n.snapshot)}>
                    {n.purpose === 'excluded' ? 'Excluded reading' : 'Scope note'} · {n.option === 'Proposal' ? subject : n.option || 'Scope unknown'} · line {n.line} · {n.quote}
                  </button>
                </div>)}
              </div>}
              {verdict.review.unknowns?.[0] && verdict.review.unknowns[0] !== verdict.summary_verdict_rationale && <p><strong>Open question</strong> · {readable(verdict.review.unknowns[0])}</p>}
              {verdict.review.obligations?.map(item => <div key={item.assumption_id} className="rounded-lg bg-black/20 p-3">
                <strong>Dependency · {item.status}</strong>
                <p>{item.statement}</p>
                <p className="mt-1 text-xs">{item.reason}</p>
                {item.citation && <p className="mt-2">Line {item.citation.line} · {item.citation.quote}</p>}
                {onInspect && <button className="mt-2 underline" onClick={() => onInspect(item.assumption_id)}>Inspect dependency</button>}
              </div>)}
              <p><strong>Next test</strong> · {followUp} · {verdict.review.next_check}</p>
              <p><strong>When to reconsider</strong> · {followUp} · {verdict.review.reversal}</p>
              <div className="flex flex-wrap gap-4 py-2">
                {onScenario && <button className="underline" onClick={onScenario}>Test a change locally</button>}

              </div>
              <p className="font-semibold">{recordedMode(r)}</p>
              {note && <aside aria-label="Focused advice" className="space-y-2 rounded-xl border border-amber-400/40 bg-slate-950 p-4 text-slate-200">
                <h3 className="font-semibold text-amber-200">{note.simulated && 'Simulated specialist example · fixture · '}{note.role.replace(/_/g,' ')} · {note.status}</h3>
                <p>Optional advice cannot verify evidence or approve a change.</p>
                <p>{note.reason}</p>
                <button className="text-left underline" onClick={() => onInspect?.(note.target)}>{note.statement}</button>
                <p>Affected group · {note.cohort}</p>
                {note.source ? <button className="text-left underline" onClick={() => {
                  const s = note.source!;
                  onEvidence?.(note.target, s.evidence_id, s.line, s.snapshot);
                }}>Line {note.source.line} · {note.source.quote}</button> : <p>No supporting line supplied.</p>}
                {note.hypothesis && <>
                  <p>Hypothesis · {note.hypothesis}</p>
                  <p>Uncertainty · {note.uncertainty}</p>
                  <p>Test · {note.test}</p>
                  <p>Reconsider · {note.reversal}</p>
                </>}
              </aside>}
              {onChallenge && challengeScope && trial && r?.challenge_targets &&
                <ChallengeDraft trial={trial} scope={challengeScope} targets={r.challenge_targets} onRun={onChallenge}/>}

            </div>}
          </div>

          {!verdict.review && <div className="text-right shrink-0 bg-black/30 p-4 rounded-xl border border-current/20 font-mono">
            <div className="text-[11px] uppercase opacity-70">Judicial Confidence</div>
            <div className="text-2xl font-bold">{(verdict.confidence * 100).toFixed(0)}%</div>
          </div>}
        </div>
      </div>
      {error && <p role="alert" className="text-amber-200">{error}</p>}
      {trial && <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
        <span className="break-all text-slate-300">Reviewed · {trial.finished_at && new Date(trial.finished_at + 'Z').toLocaleString()} · v{trial.version} · {trial.run_id}</span>
        {record?.includes('## Technical appendix') && <button className="text-indigo-200 underline" onClick={() => {
          const blob = new Blob([record.split('## Technical appendix')[0]], {type:'text/markdown'});
          const url = URL.createObjectURL(blob);
          const link = document.createElement('a');
          link.href = url;
          link.download = 'Summary-' + trial.run_id + '.md';
          link.click();
          window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        }}>Save short summary</button>}
        <button className={actionStyle} onClick={() => {
          setError('');
          apiClient.download(caseId,trial.run_id,trial.version).catch(() => setError('Download failed. Try again.'));
        }}>Download Markdown ADR</button>
      </div>}
      {!!r?.disputes?.length && <details className="space-y-3 rounded-xl border border-slate-700 p-4 text-sm">
        <summary className="cursor-pointer">Contested evidence · {r.disputes.length}</summary>
        {r.disputes.map(d => <div key={d.target_id} className="space-y-1 break-words">
          <button className="underline" onClick={() => onInspect?.(d.target_id)}>{d.label}</button>
          <p>{d.uncertainty || r.checks.some(c => c.target_id === d.target_id &&
            c.citations.some(ref => ref.option === 'Proposal' && ref.meets === false)) ? 'Objection' : 'Comparison'} · {d.objection}</p><p>Response · {d.response}</p>
          <p>{d.concession} {d.uncertainty} {d.stop}</p>
        </div>)}
      </details>}
      {!r?.routing_version && r?.route && r.route !== 'verified' && <section className="space-y-3 rounded-xl border border-amber-400/30 p-5 text-sm break-words">
        <h3 className="font-semibold text-amber-200">Experimental advice · {unavailable ? completed ? 'Partial' : 'Unavailable' : completed ? 'Completed' : 'Skipped'}</h3>
        <p>These suggestions are unverified. Confirm them with independent evidence before changing a decision.</p>
        {r.opinions?.map((o,i) => <p key={i}>{o.role.replace(/_/g,' ')} · {o.text}
          <button className="ml-2 underline" onClick={() => onInspect?.(o.target)}>Inspect target</button></p>)}
        {r.suggestions?.map((q,i) => <p key={i}>Untested stress test · {q}</p>)}
        {r.proposed_verdict && <p>Advisory judge · {r.proposed_verdict}</p>}
        {!hasSuggestions && <p>No usable suggestions returned.</p>}
        <details><summary className="cursor-pointer">Role status and timing</summary>
          {advice.map(([role,t]) => <p key={role} className="mt-2">{role.replace(/_/g,' ')} · {t.status}
            {t.elapsed_ms != null && ' · ' + t.elapsed_ms + ' ms'} · {t.reason} {t.effect}</p>)}
        </details>
      </section>}
      {verdict.review && <details className="rounded-xl border border-slate-700 p-4">
        <summary className="cursor-pointer">Evidence checks and review history</summary>
        <ReviewTrace review={verdict.review} onInspect={onInspect} onEvidence={onEvidence}/>
      </details>}
      {record && <details className="rounded-xl border border-indigo-400/30 bg-slate-900 p-5">
        <summary className="cursor-pointer font-semibold text-indigo-200">
          {verdict.review ? 'Draft Architecture Decision Record' : 'Original saved report'}
        </summary>
        <pre className="mt-4 whitespace-pre-wrap break-words font-mono text-sm leading-6 text-slate-300">{record}</pre>
      </details>}

      {!r?.routing_version && <>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-mono uppercase text-indigo-400">Dimension 1</span>
            <span className="text-xs font-mono text-slate-400">
              {verdict.review ? 'Feasibility' : 'Conf: ' + (verdict.decision_correctness.confidence * 100).toFixed(0) + '%'}
            </span>
          </div>
          <h3 className="text-lg font-bold text-white">Decision Correctness</h3>
          <div className="inline-block px-3 py-1 rounded-lg bg-indigo-500/20 text-indigo-300 font-mono text-xs font-semibold">
            {verdict.decision_correctness.status}
          </div>
          <p className="text-xs text-slate-300 leading-relaxed">
            {verdict.decision_correctness.summary ||
              'Evaluation of whether the proposed outcome is pragmatically viable and aligned with long-term goals.'}
          </p>
        </div>

        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-mono uppercase text-purple-400">Dimension 2</span>
            <span className="text-xs font-mono text-slate-400">
              {verdict.review ? 'Strength of justification' : 'Conf: ' + (verdict.decision_justification.confidence * 100).toFixed(0) + '%'}
            </span>
          </div>
          <h3 className="text-lg font-bold text-white">Decision Justification</h3>
          <div className="inline-block px-3 py-1 rounded-lg bg-purple-500/20 text-purple-300 font-mono text-xs font-semibold">
            {verdict.decision_justification.status}
          </div>
          <p className="text-xs text-slate-300 leading-relaxed">
            {verdict.decision_justification.summary ||
              'Rigorous audit of whether claims are backed by verified evidence without logical gaps or false premises.'}
          </p>
        </div>
      </div>

      {/* Decision Drivers & Recommended Next Actions */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Drivers */}
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-4">
          <h3 className="text-sm font-bold text-white flex items-center gap-2">
            <TrendingUp className="w-4 h-4 text-indigo-400" />
            Critical Decision Drivers
          </h3>
          <ul className="space-y-2">
            {(verdict.critical_decision_drivers ?? []).map((driver, idx) => (
              <li key={idx} className="flex items-start gap-2 text-xs text-slate-300">
                <span className="w-1.5 h-1.5 rounded-full bg-indigo-400 mt-1.5 shrink-0" />
                {driver}
              </li>
            ))}
          </ul>
        </div>

        {/* Next Actions */}
        <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-4">
          <h3 className="text-sm font-bold text-white flex items-center gap-2">
            <ArrowRight className="w-4 h-4 text-emerald-400" />
            Recommended Next Actions
          </h3>
          <ul className="space-y-2">
            {(verdict.recommended_next_actions ?? []).map((act, idx) => (
              <li key={idx} className="flex items-start gap-2 text-xs text-slate-300">
                <span className="font-mono text-[10px] text-emerald-400 font-bold mt-0.5">
                  0{idx + 1}.
                </span>
                {act}
              </li>
            ))}
          </ul>
        </div>
      </div>
      </>}

      {!!verdict.review?.options?.length && <details className="space-y-3">
        <summary className="cursor-pointer text-lg font-semibold">Options considered</summary>
        <div className="grid gap-3 md:grid-cols-3">
          {verdict.review.options.map(o => <div key={o.option} className="space-y-2 rounded-xl border border-slate-800 bg-slate-900 p-4 text-sm">
            {r?.investigation?.option === o.option && <p>{r.investigation.summary}</p>}
            {r?.comparison_table?.find(entry => entry.option === o.option)?.cells.filter(c => c.judgment).map(c =>
              <p key={c.target_id}>{c.judgment}</p>)}
            <p className="text-xs uppercase text-indigo-300">{o.option}</p><h4 className="font-semibold">{o.title}</h4>
            {!r?.checks.some(row => row.citations.some(c => c.option === o.option)) &&
              <p className="text-amber-200">Untested option · investigate before choosing</p>}
            <p>{o.cost.join(' ')}</p><p className="text-amber-200">{o.unmet.join(' · ')}</p>
            <p className="text-slate-300">{o.failure} {o.test}</p>
          </div>)}
        </div>
      </details>}
      {!!verdict.unresolved_questions?.length && <details className="rounded-xl border border-amber-400/30 p-5">
        <summary className="cursor-pointer mb-2 font-semibold text-amber-200">Open questions</summary>
        {verdict.unresolved_questions.map((text,i) => <p className="mb-2 text-sm" key={i}>{text}</p>)}
        {verdict.review?.disputes?.filter(d => d.uncertainty).map(d =>
          <button className="mr-4 text-indigo-200 underline" key={d.target_id} onClick={() => onInspect?.(d.target_id)}>Inspect {d.label}</button>)}
      </details>}
      {trial && <section className="space-y-4 rounded-2xl border border-indigo-400/30 bg-slate-900 p-5">
        <h3 className="font-semibold">Human decision{!secureOrigin && ' · Simulated local reviewer'}</h3>
        {trial.human_review ? <>
          <p className="text-indigo-200">{trial.human_review.action} · {trial.human_review.meaning}</p>
          <p className="break-words">{trial.human_review.notes}</p>
          {trial.human_review.override_reason && <p className="break-words">Reason · {trial.human_review.override_reason}</p>}
          <p className="text-sm text-slate-300">{trial.human_review.reviewer_id} · {new Date(trial.human_review.reviewed_at).toLocaleString()}</p>
        </> : canReview && secureOrigin ? <Assignment key={trial.run_id} id={caseId} run={trial.run_id}/> :
          canReview ? <form className="space-y-4" onSubmit={handleReview}>
          <p className="text-sm text-slate-300">Recorded as local-demo. Modifying or rejecting the recommendation requires a reason. Change engineering inputs through a new draft.</p>
          {verdict.verdict === 'INSUFFICIENT_EVIDENCE' && <p className="text-amber-200">Accepting acknowledges missing evidence. Technical approval remains unavailable.</p>}
          <fieldset className="flex flex-wrap gap-4"><legend className="mb-2 text-sm">Choose a decision</legend>
            {(['ACCEPT','MODIFY','REJECT'] as const).map(action => <label key={action} className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-600 px-4 py-2 text-sm">
              <input type="radio" name="action" required value={action} checked={action === reviewAction} onChange={() => setReviewAction(action)}/>{action}
            </label>)}
          </fieldset>
          {hasSuggestions && <label className="block text-sm">Optional advice
            <select aria-label="Optional advice" className={inputStyle} value={adviceDecision} onChange={e => setAdviceDecision(e.target.value)}>
              <option value="">No decision on advice</option>
              <option>Accepted for follow-up</option><option>Rejected</option><option>Mixed — see review notes</option>
            </select></label>}
          <label className="block text-sm">Review notes (required)<textarea maxLength={4000} required className={inputStyle} value={reviewNotes} onChange={e => setReviewNotes(e.target.value)}/></label>
          {override && <label className="block text-sm">Override reason (required)<textarea maxLength={4000} required className={inputStyle} value={overrideReason} onChange={e => setOverrideReason(e.target.value)}/></label>}
          <p role="status" id="review-hint" className="text-sm text-amber-200">
            {submitting ? 'Saving decision…' : missing.join(' · ')}
          </p>
          <button className={actionStyle} aria-describedby="review-hint" disabled={submitting || !!missing.length}>Record decision</button>
        </form> : <p>No human decision recorded for this run. Only the latest completed run can be reviewed.</p>}
      </section>}
    </div>
  );
};
