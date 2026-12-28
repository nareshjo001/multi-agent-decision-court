import React from 'react';
import { ReviewState } from '../types';

export function recordedMode(review?: ReviewState) {
  if (!review) return 'Saved mode and attempts unknown';
  const note = review.challenge;
  if (note?.simulated && note.attempts === 0 && !review.calls?.length)
    return 'Simulated specialist example · local fixture · 0 external attempts';
  if (review.route === 'verified' && review.calls?.length === 0)
    return 'Local evidence checks · 0 model requests';
  if (review.calls?.length)
    return 'Recorded attempts · ' + review.calls.length + ' · ' +
      review.calls.map(call => [call.mode || 'Mode unknown', call.model, call.status].join(' · ')).join(', ');
  const attempts = note?.attempts ?? review.calls?.length ?? 'unknown';
  return (review.route || 'Saved mode unknown') + ' · Model attempts · ' + attempts;
}

type Check = ReviewState['checks'][number];
type Reading = Check['citations'][number];

export function readingLabel(ref: Reading) {
  if (ref.location?.raw) return [ref.option, ref.location.raw, ref.location.path, 'line ' + ref.location.quote_line,
    ref.revision || ref.source_id?.slice(-8)].join(' · ');
  if (!ref.option) return 'Option unknown · ' + ref.quote;
  return ref.quote.split('|')[0].trim() === ref.option ? ref.quote : ref.option + ' · ' + ref.quote;
}

export function observations(review: ReviewState) {
  const groups = new Map<string, {ref: Reading; roles: {row: Check; result: string}[]}>();
  for (const row of review.checks) {
    for (const ref of row.citations) {
      const key = JSON.stringify([ref.source_id, ref.evidence_id, ref.snapshot, ref.revision,
        ref.location, ref.option, ref.quote]);
      const group = groups.get(key) || {ref, roles: [] as {row: Check; result: string}[]};
      const result = ref.meets == null ? ref.relation : ref.meets ? 'meets' : 'misses';
      group.roles.push({row, result});
      groups.set(key, group);
    }
  }
  return [...groups.values()].sort((a, b) =>
    Number(b.ref.option === review.selected_option) - Number(a.ref.option === review.selected_option));
}

export const roleName = (row: Check) => row.hard ? 'Hard requirement' : row.kind === 'claim' ? 'Claim' : 'Requirement';

export function ImpactSummary({review}: {review: ReviewState}) {
  const impact = review.impact;
  if (!impact) return null;
  return <div className="space-y-2 break-words rounded-xl border border-slate-700 p-4 text-sm">
    <h4 className="font-medium">{impact.mode === 'full' ? 'Full review' : 'Selective review'} · {impact.recomputed.length} rechecked · {impact.reused.length} reused</h4>
    <p className="text-slate-300">{impact.reason} Comparisons, relevant disputes and the final recommendation were reviewed again.</p>
    {impact.baseline && <p className="text-xs text-slate-400">Prior trial · {impact.baseline}</p>}
    {impact.findings.map(f => <div key={f.target_id} className="rounded-lg bg-slate-950 p-3">
      <p className="text-amber-200">{f.label} · {f.before || 'New'} → {f.after || 'Removed'}</p>
      {f.previous && <p className="mt-1 text-slate-400">Previously · {f.previous}</p>}
      {f.current && <p className="mt-1">Now · {f.current}</p>}
    </div>)}
    {impact.previous_outcome && !impact.findings.length && <p>Verified findings stayed the same.</p>}
    <details><summary className="cursor-pointer text-indigo-200">Which checks ran and why?</summary>
      {review.checks.map(c => <p key={c.target_id} className="my-2">
        {impact.reused.includes(c.target_id) ? 'Reused · same verified inputs' : 'Rechecked'} · {c.label} · {c.target_id}
      </p>)}
      {impact.paths.map(([a,b],i) => <p key={i} className="text-xs text-amber-200">{a} → {b}</p>)}
    </details>
  </div>;
}


export function ReviewTrace({ review, onInspect, onEvidence }: {
  onEvidence?: (target: string, id: string, line: number, snapshot?: string) => void; review: ReviewState; onInspect?: (id: string) => void }) {
  return <section className="space-y-4 rounded-2xl border border-slate-700 bg-slate-900 p-5">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">Evidence and requirements</h3>
      <span className="break-all font-mono text-xs text-slate-400">Version {review.version} · {review.run_id}</span>
    </div>
    <ImpactSummary review={review}/>
    {review.errors.map((error, i) => <p key={i} className="text-rose-300">{error}</p>)}
    {review.selection && <details className="rounded-xl border border-slate-700 bg-slate-950 p-4 text-sm">
      <summary className="cursor-pointer font-medium text-indigo-200">How evidence was selected</summary>
      <p className="mt-3 text-slate-400">Search rank measures relevance. Only verified passages can support a decision.</p>
      {Object.values(review.selection).filter(s => s.included).map(s =>
        <details key={s.target_id} className="mt-3 break-words border-t border-slate-800 pt-3">
          <summary className="cursor-pointer">
            {review.checks.find(row => row.target_id === s.target_id)?.label || s.target_id}
            <span className="ml-2 text-slate-400">{s.included?.length} included · {s.excluded?.length} excluded</span>
          </summary>
          <div className="mt-2 space-y-2 text-xs leading-5 text-slate-300">
            <p>{s.role} · {s.rules}</p>
            <p>{s.input_estimate} estimated input tokens total · {s.limit} per batch including {s.output_reserve} reserved for output</p>
            {s.paths?.map(p => <p key={p} className="break-all font-mono">{p}</p>)}
            {[...s.flags || [], ...s.gaps || []].map((g, i) => <p key={i} className="text-amber-200">{g}</p>)}
            {s.included?.map((p, i) => <div key={i} className="rounded bg-slate-900 p-2">
              <p className="text-emerald-200">Batch {p.batch} · {p.path || p.evidence_id}
                {p.page && ' · page ' + p.page} · lines {p.line_start}–{p.line_end}</p>
              <p>{p.reason.join(' · ')} · {p.path_taken}</p>
              <p className="break-all font-mono">{p.source_id} · {p.evidence_id} · {p.revision || p.snapshot}</p>
            </div>)}
            {s.excluded?.map((p, i) => <p key={i} className="break-all">Excluded · {p.path || p.evidence_id} · {p.reason}</p>)}
          </div>
        </details>)}
      {!!review.calls?.length && <details className="mt-4 border-t border-slate-800 pt-3">
        <summary className="cursor-pointer">Model usage · {review.calls.length} attempts</summary>
        {review.calls.map((c, i) => <div key={i} className="mt-3 break-words text-xs leading-5">
          <p>{c.role} · {c.mode} · {c.model} · attempt {c.attempt} · {c.status}</p>
          <p className="text-slate-400">{c.usage ? 'Provider tokens · ' + Object.entries(c.usage).map(([k,v]) => k + ' ' + v).join(' · ')
            : c.input_estimate + ' estimated input tokens'} · {c.output_reserve} reserved for output</p>
          <p className="break-all text-slate-400">{[...c.target_ids, ...c.evidence_ids].join(' · ')}</p>
          {c.gap && <p className="text-amber-200">{c.gap}</p>}
        </div>)}
      </details>}
    </details>}
    {review.checks.map(row => {
      const color = row.conflict || ['UNSATISFIED', 'CONTRADICTED'].includes(row.status)
        ? 'text-rose-300' : row.status === 'UNKNOWN' ? 'text-amber-200' : 'text-emerald-300';
      return <article key={row.target_id} className="space-y-2 rounded-xl border border-slate-800 bg-slate-950 p-4">
        <div className="flex flex-wrap justify-between gap-2 text-xs font-medium uppercase tracking-wide">
          <span className="text-slate-400">{roleName(row)}</span>
          <span className={color}>{row.status}{row.conflict && ' · conflicting readings'}</span>
        </div>
        <h4 className="break-words font-medium">{row.label}</h4>
        {onInspect && <button className="text-sm text-indigo-300 underline" onClick={() => onInspect(row.target_id)}>Inspect in graph</button>}
        {row.context?.map((note, i) => <blockquote key={i} className="break-words border-l-2 border-amber-400 pl-3 text-sm">
          <strong>{note.purpose === 'excluded' ? 'Excluded' : 'Context only'} · </strong>{note.quote}<footer className="mt-1 text-xs text-slate-400">{note.evidence_id} · line {note.line}
            {onEvidence && <button className="ml-2 underline" onClick={() => onEvidence(row.target_id, note.evidence_id, note.line, note.snapshot)}>Open context</button>}</footer>
        </blockquote>)}
        {row.gaps.map((gap, i) => <p key={i} className="text-sm text-amber-200">{gap}</p>)}
        {row.citations.map((ref, i) => <details key={i} className="rounded-lg bg-slate-900 px-3 py-2 text-sm">
          <summary className="cursor-pointer break-words">
            <span className="mr-2 font-mono text-xs text-indigo-300">{ref.relation}</span>{ref.location.path} · line {ref.location.quote_line} · {ref.reason}
          </summary>
          <blockquote className="my-3 whitespace-pre-wrap break-words border-l-2 border-indigo-500 pl-3">{ref.quote}</blockquote>
          {onEvidence && ref.location.quote_line && <button className="underline text-indigo-200"
            onClick={() => onEvidence(row.target_id, ref.evidence_id, Number(ref.location.quote_line), ref.snapshot)}>Open source line {ref.location.quote_line}</button>}
          <div className="space-y-1 break-all font-mono text-xs text-slate-400">
            <p>{ref.location.path} {ref.location.page && ' · page ' + ref.location.page}
              {ref.location.section && ' · ' + ref.location.section} · line {ref.location.quote_line} (excerpt {ref.location.line_start}–{ref.location.line_end})</p>
            {ref.location.workload && <p>Workload · {ref.location.workload}</p>}
            <p>{ref.source_id} · {ref.evidence_id}</p>
            <p>Revision · {ref.revision || 'Snapshot only'}</p>
            <p>Snapshot · {ref.snapshot}</p>
          </div>
        </details>)}
      </article>;
    })}
  </section>;
}
