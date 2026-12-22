import React from 'react';
import { ReviewState } from '../types';

export function ReviewTrace({ review }: { review: ReviewState }) {
  return <section className="space-y-4 rounded-2xl border border-slate-700 bg-slate-900 p-5">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">Evidence and requirements</h3>
      <span className="break-all font-mono text-xs text-slate-400">Version {review.version} · {review.run_id}</span>
    </div>
    {review.errors.map((error, i) => <p key={i} className="text-rose-300">{error}</p>)}
    {review.checks.map(row => {
      const color = row.conflict || ['UNSATISFIED', 'CONTRADICTED'].includes(row.status)
        ? 'text-rose-300' : row.status === 'UNKNOWN' ? 'text-amber-200' : 'text-emerald-300';
      return <article key={row.target_id} className="space-y-2 rounded-xl border border-slate-800 bg-slate-950 p-4">
        <div className="flex flex-wrap justify-between gap-2 text-xs font-medium uppercase tracking-wide">
          <span className="text-slate-400">{row.hard ? 'Hard requirement' : row.kind}</span>
          <span className={color}>{row.status}{row.conflict && ' · conflicting readings'}</span>
        </div>
        <h4 className="break-words font-medium">{row.label}</h4>
        {row.gaps.map((gap, i) => <p key={i} className="text-sm text-amber-200">{gap}</p>)}
        {row.citations.map((ref, i) => <details key={i} className="rounded-lg bg-slate-900 px-3 py-2 text-sm">
          <summary className="cursor-pointer break-words">
            <span className="mr-2 font-mono text-xs text-indigo-300">{ref.relation}</span>{ref.reason}
          </summary>
          <blockquote className="my-3 whitespace-pre-wrap break-words border-l-2 border-indigo-500 pl-3">{ref.quote}</blockquote>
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
