import React, { useEffect, useRef, useState } from 'react';
import { CaseResponse, DecisionCaseData, DraftInput, ProviderScope } from '../types';
import { apiClient } from '../api/client';

export const inputStyle = 'mt-1.5 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2.5 text-sm text-slate-100 focus:border-indigo-400 focus:outline-none';
export const actionStyle = 'rounded-lg bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50';

const labels = {
  title: 'Decision title', current_system: 'Current system', problem: 'Problem or symptom',
  proposed_decision: 'Proposed change', target_metric: 'Target metric and value', units: 'Units',
  workload: 'Workload', context: 'Context', hard_requirements: 'Hard requirements',
  requirements: 'Soft requirements', constraints: 'Constraints', assumptions: 'Assumptions',
  alternatives: 'Alternatives', known_gaps: 'Known gaps', claims: 'Claims to check',
};
type Key = keyof typeof labels;
const lists = new Set<Key>(['requirements', 'hard_requirements', 'constraints', 'assumptions', 'alternatives', 'known_gaps', 'claims']);
export type FormState = Partial<Record<Key, string>>;
export const splitLines = (value = '') => value.split('\n').map(s => s.trim()).filter(Boolean);
export function toDraft(form: FormState): DraftInput {
  return Object.fromEntries((Object.keys(labels) as Key[]).map(k =>
    [k, lists.has(k) ? splitLines(form[k]) : form[k]?.trim() || null]));
}
function fromDraft(d: DecisionCaseData): FormState {
  return {
    title: d.title, current_system: d.current_system, problem: d.problem, proposed_decision: d.proposed_decision,
    target_metric: d.target_metric, units: d.units, workload: d.workload, context: d.context,
    hard_requirements: d.requirements.filter(r => r.is_critical).map(r => r.description).join('\n'),
    requirements: d.requirements.filter(r => !r.is_critical).map(r => r.description).join('\n'),
    constraints: d.constraints.map(c => c.description).join('\n'),
    assumptions: '',
    alternatives: d.alternatives.map(a => a.title).join('\n'),
    known_gaps: d.known_gaps?.join('\n'), claims: d.claims.map(c => c.statement).join('\n'),
  };
}

export function DraftFields({ form, change, inferred = [], compact = false, adding = false }: {
  compact?: boolean; adding?: boolean;
  form: FormState; change: (data: FormState) => void; inferred?: string[];
}) {
  return <div className="grid gap-4 sm:grid-cols-2">
    {(Object.keys(labels) as Key[]).map(key => {
      if (compact && !['problem','proposed_decision','workload','claims','hard_requirements'].includes(key)) return null;
      const required = key === 'problem' || key === 'proposed_decision';
      return <label key={key} className={'text-sm text-slate-300 ' + (key === 'claims' ? 'sm:col-span-2' : '')}>
        {adding && key === 'assumptions' ? 'New assumptions' : labels[key]}{required && ' *'}
        {inferred.includes(key) && <span className="ml-2 text-amber-300">Suggested · verify</span>}
        <textarea className={inputStyle} value={form[key] ?? ''} required={required}
          rows={lists.has(key) ? 3 : 2}
          placeholder={lists.has(key) ? 'One per line' : required ? 'Required' : 'Unknown if empty'}
          onChange={event => change({ ...form, [key]: event.target.value })} />
      </label>;
    })}
  </div>;
}

export function routeDescription(route = 'verified') {
  const requests: Record<string, string> = {
    assumptions: 'One assumption challenge', critique: 'One technical critique',
    targeted: 'Up to four specialist requests', full: 'Up to five requests including a second opinion',
  };
  return requests[route] ? requests[route] + ' per trial when applicable. Retries can add calls and delay. Advice cannot change verified facts.'
    : 'Local verification only. No model calls. The graph and What-If remain available.';
}

export function ProviderBanner({ scope }: {scope: ProviderScope}) {
  return <div className="rounded-xl border border-amber-400/30 bg-amber-500/5 px-4 py-3 text-sm text-amber-200 break-words">
    <strong>{scope.mode === 'DEMO' ? 'DEMO · Simulated output' : 'LIVE provider configured'}</strong>
    <span className="ml-3">{scope.provider} / {scope.model}{scope.fallback && ' (permitted fallback ' + scope.fallback + ')'} · {scope.destination}</span>
    <p className="mt-1 text-xs">Only confirmed decision fields and selected excerpts enter the review. The server stores drafts and history. Assigned reviewers see a summary and any evidence you explicitly share. Check any wording copied into the fields.</p>
  </div>;
}

type ProofEdit = {
  action?: 'confirm' | 'retire' | 'reopen' | 'proposal_only';
  reason?: string;
  evidence_id?: string;
  line?: number;
  statement?: string;
};

export function ReviewDraft({ item, scope, onConfirmed }: {
  item: CaseResponse; scope: ProviderScope; onConfirmed: () => void;
}) {
  const d = item.data;
  const [form, setForm] = useState(() => fromDraft(d));
  const [proof, setProof] = useState<Record<string, ProofEdit>>({});
  function updateProof(id: string, edit: ProofEdit) {
    setProof(previous => ({...previous, [id]: {...previous[id], ...edit}}));
    setConsent(false);
  }
  const [included, setIncluded] = useState<string[]>(() => d.confirmed &&
    (Object.keys(scope) as (keyof ProviderScope)[]).every(k => d.provider_scope?.[k] === scope[k]) ? d.included_evidence_ids :
    scope.mode === 'DEMO' && d.included_evidence_ids?.length ? d.included_evidence_ids :
    scope.mode === 'DEMO' ? d.evidence.filter(e => e.metadata?.origin === 'narrative').map(e => e.evidence_id) : []);
  const [links, setLinks] = useState<string[][]>(() => d.claims.map(c => c.source_evidence_ids ?? []));
  function updateForm(next: FormState) {
    const previous = splitLines(form.claims);
    const after = splitLines(next.claims);
    if (previous.length !== after.length) {
      setLinks(after.map(text => links[previous.indexOf(text)] ?? []));
    }
    setForm(next);
    setConsent(false);
  }
  const [priority, setPriority] = useState(d.comparison_priority || '');
  const [complexity, setComplexity] = useState(d.complexity_reason || '');
  const [choice, setRoute] = useState('verified');
  const [consent, setConsent] = useState(false);
  const version = useRef(item.version);
  useEffect(() => {
    if (version.current === item.version) return;
    version.current = item.version;
    setRoute('verified');
    setConsent(false);
    if (d.confirmed) {
      setForm(fromDraft(d));
      setProof({});
      setLinks(d.claims.map(c => c.source_evidence_ids ?? []));
      setIncluded(d.included_evidence_ids);
    } else {
      const available = new Set(d.evidence.map(e => e.evidence_id));
      setIncluded(ids => ids.filter(id => available.has(id)));
      setLinks(prior => prior.map(ids => ids.map(id => {
        if (available.has(id)) return id;
        return d.evidence.find(e => e.metadata?.replaces === id)?.evidence_id || '';
      }).filter(Boolean)));
    }
    // New excerpts added while editing stay excluded until explicitly selected.
  }, [item.version, d]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const claims = splitLines(form.claims);
  const causal = claims.some(c => /\b(because|therefore|causes?|guarantees?|improves?|faster|reduces?|scales?|always)\b/i.test(c));
  const scaling = claims.some(c => /\b(linear(?:ly)?|scalability|scal(?:e|es|ing)|amdahl|little's law|consensus)\b/i.test(c));
  const assumptions = causal || d.assumptions.length > 0 || splitLines(form.assumptions).length > 0;
  const route = (choice === 'assumptions' && !assumptions) || (choice === 'critique' && !causal && !scaling)
    ? 'verified' : choice;
  const original = fromDraft(d);
  const changed = (Object.keys(labels) as Key[]).filter(k => (form[k] || '') !== (original[k] || ''));
  const selected = d.evidence.filter(e => included.includes(e.evidence_id));

  async function confirm(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await apiClient.confirm(item.case_id, {
        version: item.version, included_evidence_ids: included,
        edits: {...toDraft(form), assumptions: [
          ...d.assumptions.map(a => proof[a.assumption_id]?.statement?.trim() || a.statement),
          ...splitLines(form.assumptions),
        ]},
        assumption_ids: [...d.assumptions.map(a => a.assumption_id), ...splitLines(form.assumptions).map(() => null)],
        dependency_reviews: d.assumptions.flatMap(({assumption_id}) => {
          const edit = proof[assumption_id];
          return edit?.action ? [{assumption_id, action: edit.action, reason: edit.reason,
            evidence_id: edit.evidence_id, line: edit.line}] : [];
        }),
        provider_scope: scope, allow_live: route !== 'verified' && consent, review_mode: route,
        comparison_priority: priority, complexity_reason: complexity,
        claim_sources: claims.map((_, i) => (links[i] ?? []).filter(id => included.includes(id))),
      });
      onConfirmed();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Check the assumption, proof and scope fields.');
    } finally { setBusy(false); }
  }
  return <form className="space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-6" onSubmit={confirm}>
    <ProviderBanner scope={scope}/>
    <div>
      <h2 className="text-xl font-bold">Review the decision · Version {item.version}</h2>
      <p className="mt-2 text-sm text-slate-400">Add sources in Evidence. Check each new excerpt to include it. Check supplied fields and suggestions, then confirm a new version. Empty optional fields stay unknown.</p>
      {d.raw_text && <details className="mt-3 text-sm text-indigo-300">
        <summary className="cursor-pointer">Original narrative · saved with this draft</summary>
        <pre className="mt-3 whitespace-pre-wrap break-words text-slate-300">{d.raw_text}</pre>
      </details>}
    </div>
    <details className="rounded-lg border border-indigo-400/30 p-4 text-sm text-slate-300">
      <summary className="cursor-pointer font-medium text-indigo-200">How the court checks a limit</summary>
      <p className="mt-3">Use one limit per line. For example, enter <code>Cost &lt;= 10</code> as a hard requirement and add <code>Cost = 11</code> as evidence. This blocks approval.</p>
      <p className="mt-3">For <code>p95 latency &lt;= 200 ms</code>, add a measurement with the same workload, units and percentile. Link it to the claim below. On separate lines, enter <code>Current | p95 latency = 250 ms</code> and <code>p95 latency = 180 ms</code>.</p>
      <p className="mt-3">This bounded check covers cost (including explicit support or transfer scope), latency, staleness, age, replica lag, throughput, restart survival, duplicate charges, prior reader failures and operational steps. Use whole numbers for incident counts. For immediate freshness, use <code>Staleness &lt;= 0 ms</code> with a dated measurement, workload, environment, time window and test method. Label alternative readings with their exact option name followed by a vertical bar. Unmatched text stays unverified.</p>
    </details>
    {d.title === 'Guided review · Redis or index' && <aside className="rounded-lg bg-indigo-950 p-4 text-sm">
      First include the baseline, Redis and operations excerpts. Check the load mismatch.
      Then review this draft again with both index measurements included. Open What changed and
      tighten the hard latency requirement from 200 to 100 ms. Compare the saved decisions.
    </aside>}
    <p className="text-sm text-slate-300">Unresolved assumptions and gaps block approval.
      For a nonblocking note, use “Informational: note because reason”. For a support charge,
      specify “Monthly cost including support &lt;= $10” or “Monthly cost excluding support &lt;= $10”.</p>
    <DraftFields form={form} change={updateForm} inferred={d.inferred_fields} adding={!!d.assumptions.length}/>
    {(!form.target_metric?.trim() || !form.workload?.trim()) &&
      <p className="text-sm text-amber-300">If performance determines this choice, specify the target and workload. You can continue with these unknown.</p>}
    <h3 className="font-semibold">Include in this review · {selected.length} of {d.evidence.length} excerpts</h3>
    {d.evidence.map(e => <details key={e.evidence_id} open={!included.includes(e.evidence_id)} className="rounded-lg border border-slate-700 p-3">
      <summary className="cursor-pointer break-words text-sm">{included.includes(e.evidence_id) ? 'Included' : 'Excluded'} · {e.source_reference}</summary>
      <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={included.includes(e.evidence_id)}
        onChange={ev => {
          setConsent(false);
          setIncluded(ev.target.checked ? [...included, e.evidence_id] : included.filter(id => id !== e.evidence_id));
        }}/>Include this excerpt</label>
      <p className="my-2 text-xs text-slate-400">{e.provenance_reason}</p>
      {e.metadata?.limitations?.map((note: string) => <p key={note} className="text-xs text-amber-300">{note}</p>)}
      <pre className="mt-3 max-h-52 overflow-auto whitespace-pre-wrap text-xs">{e.content}</pre>
    </details>)}
    {!selected.length && <p className="text-sm text-amber-300">Without a selected source, the result will be insufficient evidence.</p>}
    {!!d.assumptions.length && <section className="space-y-3">
      <h3 className="font-semibold">Decision dependencies</h3>
      <p className="text-sm text-slate-300">Existing assumptions stay with the case. A full audit can support an exact statement.
        For other wording, link a verified line and explain who or what it covers. Retiring a dependency requires a change of scope.</p>
      {d.assumptions.map(a => {
        const id = a.assumption_id;
        const edit = proof[id] || {};
        const source = selected.find(e => e.evidence_id === edit.evidence_id);
        return <fieldset key={id} className="space-y-3 rounded-lg border border-slate-700 p-4 text-sm">
          <legend className="text-xs text-indigo-200">{id}</legend>
          <label className="block">Dependency statement
            <input className={inputStyle} required pattern=".*\S.*" value={edit.statement ?? a.statement}
              onChange={e => updateProof(id, {statement: e.target.value})}/>
          </label>
          {a.decision && <p className="text-slate-300">Last review · v{a.decision.version} · {a.decision.reason}</p>}
          <label className="block">Evidence decision
            <select className={inputStyle} value={edit.action ?? ''}
              onChange={e => updateProof(id, {action: (e.target.value || undefined) as ProofEdit['action'],
                evidence_id: undefined, line: undefined, reason: ''})}>
              <option value="">Recheck existing evidence</option>
              <option value="confirm">Confirm a source line</option>
              <option value="reopen">Reopen for fresh proof</option>
              <option value="proposal_only">Limit this blocker to the proposal</option>
              <option value="retire">Retire after changing scope</option>
            </select>
          </label>
          {edit.action === 'confirm' && <>
            <label className="block">Approved excerpt
              <select aria-label="Approved excerpt" required className={inputStyle} value={source?.evidence_id ?? ''}
                onChange={e => updateProof(id, {evidence_id: e.target.value, line: undefined})}>
                <option value="">Choose an included excerpt</option>
                {selected.map(e => <option key={e.evidence_id} value={e.evidence_id}>{e.source_reference}</option>)}
              </select>
            </label>
            {source && <label className="block">Supporting line
              <select aria-label="Supporting line" required className={inputStyle} value={edit.line ?? ''}
                onChange={e => updateProof(id, {line: Number(e.target.value) || undefined})}>
                <option value="">Choose the exact line</option>
                {source.content.split(/\r?\n/).map((text, index) => {
                  const line = (source.metadata.line_start || 1) + index;
                  return text.trim() && <option key={line} value={line}>{line} · {text.slice(0, 110)}</option>;
                })}
              </select>
            </label>}
          </>}
          {(edit.action === 'confirm' || edit.action === 'retire' || edit.action === 'proposal_only') && <label className="block">
            {edit.action === 'confirm' ? 'Why this line covers the whole dependency' :
              edit.action === 'proposal_only' ? 'Why the alternatives are independent of this blocker' :
              'Why the new scope no longer depends on this'}
            <textarea className={inputStyle} required minLength={10} maxLength={500} value={edit.reason ?? ''}
              onChange={e => updateProof(id, {reason: e.target.value})}/>
          </label>}
        </fieldset>;
      })}
    </section>}
    {claims.map((text, i) => <div key={i} id={'claim-input-' + d.claims[i]?.claim_id} tabIndex={-1} className="space-y-2 rounded-lg bg-slate-950 p-4 text-sm">
      <div className="text-xs uppercase text-indigo-300">{d.claims[i]?.origin || 'supplied'} {d.claims[i]?.source_line && ' · narrative line ' + d.claims[i].source_line}</div>
      <p>{text}</p>
      {/percentile (response time|latency)|milliseconds?/i.test(text) && <p className="text-amber-200">
        Confirm interpretation · {text.replace(/^(?:keep (?:the )?)?(\d{2})th percentile (?:response time|latency)\b/i, 'p$1 latency').replace(/\bmilliseconds?\b/gi, 'ms')}
      </p>}
      {d.claims[i]?.original_statement && d.claims[i].original_statement !== text &&
        <p className="text-xs text-slate-400">Original wording · {d.claims[i].original_statement}</p>}
      {!!selected.length && <label className="block text-slate-400">Source excerpts for this claim · select any that apply
        <select className={inputStyle} multiple value={links[i] ?? []} onChange={event => {
          const next = [...links];
          next[i] = Array.from(event.target.selectedOptions, o => o.value);
          setConsent(false);
          setLinks(next);
        }}>{selected.map(e => <option key={e.evidence_id} value={e.evidence_id}>{e.source_reference} · {e.content.slice(0, 80)}</option>)}</select>
      </label>}
      {selected.filter(e => links[i]?.includes(e.evidence_id)).map(e => <button type="button" key={e.evidence_id}
        className="block text-left text-amber-200 underline" onClick={() => {
          setLinks(old => old.map((ids,j) => j === i ? ids.filter(id => id !== e.evidence_id) : ids));
          setConsent(false);
        }}>Remove incorrect link · {e.source_reference}</button>)}
      {!!selected.length && <p className="text-xs text-slate-400">Removing a link keeps the excerpt searchable. Uncheck the excerpt above to exclude it from the new version.</p>}
    </div>)}
    <details className="rounded-lg border border-slate-700 p-4 text-sm">
      <summary className="cursor-pointer text-indigo-200">Comparison priorities and added complexity</summary>
      <label className="mt-3 block">When eligible options trade off, prefer
        <select value={priority} className={inputStyle} onChange={e => {setPriority(e.target.value); setConsent(false);}}>
          <option value="">Show trade-offs without choosing</option>
          <option value="latency">Latency</option><option value="cost">Cost</option>
          <option value="operational steps">Operational steps</option>
        </select>
      </label>
      <label className="mt-3 block">Additional burden that requires a simpler comparison
        <input className={inputStyle} value={complexity} maxLength={240} placeholder="Optional · e.g. on-call support"
          onChange={e => {setComplexity(e.target.value); setConsent(false);}}/>
      </label>
    </details>
    <p className="text-sm text-slate-300">Changes since opening this version · {[
      ...changed.map(k => labels[k]), ...Object.keys(proof).map(id => 'Dependency ' + id),
      ...(priority !== (d.comparison_priority || '') || complexity !== (d.complexity_reason || '') ? ['Comparison'] : []),
      ...(JSON.stringify(included) !== JSON.stringify(d.included_evidence_ids) ? ['Included evidence'] : []),
      ...(JSON.stringify(links) !== JSON.stringify(d.claims.map(c => c.source_evidence_ids ?? [])) ? ['Claim links'] : []),
    ].join(' · ') || 'No edits'}</p>
    <label className="block text-sm">Review mode
      <select id="review-mode" className={inputStyle} value={route} onChange={e => {setRoute(e.target.value); setConsent(false);}}>
        <option value="verified">Verified checks · no model calls</option>
        {assumptions && <option value="assumptions">Challenge assumptions · dependency or causal claim</option>}
        {(scaling || causal) && <option value="critique">Technical critique · {scaling ? 'scaling' : 'causal reasoning'}</option>}
        <option value="targeted">Experimental · targeted advice for unresolved questions</option>
        <option value="full">Experimental · full court with advisory judge</option>
      </select>
    </label>
    <p role="status" className="text-sm text-indigo-200">{routeDescription(route)}
      {route !== 'verified' && ' Experimental. Choose verified checks for local review. What-If stays local.'}</p>
    {scope.mode === 'LIVE' && route !== 'verified' && <label className="flex items-center gap-2 text-sm"><input type="checkbox" required checked={consent}
      onChange={ev => setConsent(ev.target.checked)}/>Allow this provider to process these fields and selected excerpts for this version, including retries and repeat trials.</label>}
    {error && <p role="alert" className="text-rose-300">{String(error)}</p>}
    <button disabled={busy} className={actionStyle}>{busy ? 'Saving…' : 'Confirm and open court'}</button>
  </form>;
}
