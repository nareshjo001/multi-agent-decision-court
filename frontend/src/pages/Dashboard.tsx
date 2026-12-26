import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, Plus, RefreshCw, Scale } from 'lucide-react';
import { apiClient } from '../api/client';
import { Portfolio } from '../types';
import { actionStyle } from '../components/DraftFields';

const groups = [
  { name: 'Drafts', states: ['DRAFT'], color: 'text-slate-300' },
  { name: 'Active trials', states: ['ANALYZING','SUBMITTED','INVESTIGATING','DEBATING','RECONCILING','JUDGING'], color: 'text-sky-300' },
  { name: 'Incomplete', states: ['FAILED','INCOMPLETE','CANCELLED'], color: 'text-amber-300' },
  { name: 'Recommendations', states: ['VERDICT_READY'], color: 'text-indigo-300' },
  { name: 'Human decisions', states: ['HUMAN_REVIEW','CLOSED'], color: 'text-emerald-300' },
];
const size = 10;

export function Dashboard() {
  const [offset, setOffset] = useState(0);
  const [counter, reload] = useState(0);
  const [page, setPage] = useState<Portfolio>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    setFailed(false);
    setPage(undefined);
    apiClient.portfolio(offset, size).then(data => {
      if (!alive) return;
      if (offset && !data.items.length) setOffset(0);
      else setPage(data);
    }).catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [offset, counter]);

  return <div className="mx-auto max-w-7xl space-y-7 px-5 py-10">
    <div className="flex flex-wrap items-center justify-between gap-4">
      <div><p className="mb-2 text-xs uppercase tracking-widest text-indigo-300">Technical decision review</p>
        <h1 className="text-3xl font-bold">Decision portfolio</h1></div>
      <div className="flex items-center gap-4">
        <button aria-label="Refresh portfolio" onClick={() => reload(n => n + 1)}><RefreshCw size={18}/></button>
        <Link className={actionStyle + ' flex items-center gap-2'} to="/create"><Plus size={17}/>New case</Link>
      </div>
    </div>
    {failed ? <div role="alert" className="rounded-xl border border-amber-400/40 p-6">
      Could not load your cases. <button className="ml-2 underline" onClick={() => reload(n => n + 1)}>Retry portfolio</button>
    </div> : !page ? <p role="status">Loading portfolio…</p> : <>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {groups.map(group => <div key={group.name} className="rounded-xl border border-slate-800 bg-slate-900 p-4">
          <dt className={'text-sm ' + group.color}>{group.name}</dt>
          <dd className="mt-2 text-3xl font-semibold tabular-nums">{group.states.reduce((n, s) => n + (page.counts[s] || 0), 0)}</dd>
        </div>)}
      </dl>
      {page.total ? <section className="overflow-hidden rounded-2xl border border-slate-800">
        <h2 className="bg-slate-900 px-5 py-4 text-sm font-semibold">Recently updated</h2>
        {page.items.map(item => {
          const group = groups.find(g => g.states.includes(item.state));
          return <Link key={item.case_id} to={'/cases/' + item.case_id}
            className="flex flex-wrap items-center gap-4 border-t border-slate-800 px-5 py-4 hover:bg-slate-900 focus-visible:-outline-offset-2">
            <div className="min-w-0 flex-1 basis-56"><h3 className="truncate font-medium">{item.title}</h3>
              <p className="mt-1 truncate text-sm text-slate-400">{item.title === item.proposed_decision ? item.problem : item.proposed_decision} · {item.case_id.slice(-7)}</p></div>
            <div className="text-sm"><span className={group?.color}>{item.recommendation && <span className="block break-words text-slate-300">Recommended by the app · {item.recommendation}</span>}
              {item.meaning ? 'Reviewer decision · ' + item.meaning : group?.name || item.state} · v{item.version}</span>
              <p className="mt-1 text-xs text-slate-400">{item.state.replace(/_/g, ' ')} · {new Date(item.updated_at + 'Z').toLocaleDateString()}</p></div>
            <ArrowUpRight size={18} className="text-slate-400"/>
          </Link>;
        })}
        <div className="flex items-center justify-between border-t border-slate-800 px-5 py-4 text-sm">
          <button className="text-indigo-200 disabled:text-slate-500" disabled={!offset} onClick={() => setOffset(offset - size)}>Previous</button>
          <span>{offset + 1}–{offset + page.items.length} of {page.total}</span>
          <button className="text-indigo-200 disabled:text-slate-500" disabled={offset + size >= page.total} onClick={() => setOffset(offset + size)}>Next</button>
        </div>
      </section> : <div className="rounded-2xl border border-dashed border-slate-700 py-14 text-center">
        <Scale className="mx-auto mb-4 text-indigo-300"/><h2 className="text-xl font-semibold">No decisions yet</h2>
        <p className="mt-2 text-sm text-slate-400">Create a case to compare a proposed change with simpler options.</p>
      </div>}
    </>}
  </div>;
}
