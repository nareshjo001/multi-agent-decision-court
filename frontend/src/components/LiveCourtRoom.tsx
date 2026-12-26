import React from 'react';
import { Gavel, Activity } from 'lucide-react';
import { CaseState, CourtEvent, ReviewState } from '../types';
import { actionStyle, routeDescription } from './DraftFields';

import {recordedMode} from './ReviewTrace';

interface Props {
  saved?: boolean;
  route?: string; caseId: string; state: CaseState; events: CourtEvent[]; onStartCourt: () => void;
  isRunning: boolean; review?: ReviewState; archived?: boolean; connection?: string;
}

export function LiveCourtRoom({saved, route, state, events, onStartCourt, isRunning, review, archived, connection}: Props) {
  const last = events[events.length - 1];
  const roles: Record<string, string> = review?.tasks
    ? Object.fromEntries(Object.entries(review.tasks).map(([name,task]) => [name,task.status]))
    : last?.data?.roles || {};
  const colors: Record<string,string> = {running:'text-sky-300', complete:'text-emerald-300',
    failed:'text-rose-300', blocked:'text-amber-300', skipped:'text-slate-400', planned:'text-indigo-300'};
  const retry = ['FAILED','CANCELLED','INCOMPLETE'].includes(state);
  return <div className="space-y-5">
    <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-700 bg-slate-900 p-5">
      <div><h2 className="flex items-center gap-2 text-lg font-semibold"><Activity size={18} className="text-indigo-300"/>
        {isRunning ? 'Review in progress' : saved ? 'Saved review progress' : 'Ready for review'}</h2>
        {!archived && <p className="mt-2 text-sm">Check evidence → Compare options → Prepare recommendation</p>}
        <p role="status" className="mt-1 text-sm text-slate-300">{last?.message || (isRunning ? 'Starting review…' : saved ? 'No saved steps available.' : 'Ready to check confirmed inputs.')} {connection}</p>
        {!isRunning && <p className="mt-2 text-sm text-indigo-200">{saved ? recordedMode(review) : routeDescription(route)}</p>}
        {review && <p className="mt-2 text-sm">{Object.values(roles).filter(s => s === 'complete').length} steps completed · {review.unknowns?.length ?? 0} recorded gaps</p>}</div>
      {!archived && route === 'challenge' && !isRunning && <p>For a fresh challenge, confirm the inputs again from Decision. If interrupted, reopen Review draft and run a local review.</p>}
      {!archived && route !== 'challenge' && <button className={actionStyle + ' flex items-center gap-2'} disabled={isRunning} onClick={onStartCourt}>
        <Gavel size={17}/>{isRunning ? 'Review in progress' : retry ? 'Retry as new trial' : state === 'DRAFT' ? 'Review decision' : 'Run another review'}
      </button>}
    </div>
    {(!!Object.keys(roles).length || !!events.length) && <details className="space-y-4">
      <summary className="cursor-pointer text-indigo-200">Review tasks and event history</summary>
    {!!Object.keys(roles).length && <section>
      <h3 className="mb-3 text-sm font-semibold">Review steps</h3>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {Object.entries(roles).map(([role,status]) => <div key={role} className="rounded-xl border border-slate-800 bg-slate-900 p-4">
          <div className="flex justify-between gap-2 text-sm"><span className="capitalize">{role.replace(/_/g,' ')}</span>
            <span className={colors[status]}>{status === 'planned' ? 'selected' : status}</span></div>
          {review?.tasks?.[role] && <p className="mt-2 text-xs leading-5 text-slate-400">{review.tasks[role].elapsed_ms != null && review.tasks[role].elapsed_ms + ' ms · '}{review.tasks[role].reason} {review.tasks[role].effect}</p>}
        </div>)}
      </div>
    </section>}
    {!!events.length && <section className="rounded-xl border border-slate-800 p-5">
      <h3 className="mb-3 font-semibold">Saved events</h3>
      <ol className="max-h-80 overflow-y-auto" tabIndex={0} aria-label="Saved events">
        {events.map((e,i) => <li key={e.event_id} data-sequence={e.sequence || i+1} className="flex gap-3 border-t border-slate-800 py-3 text-sm">
          <span className="font-mono text-indigo-300">{e.sequence || i+1}</span>
          <time dateTime={e.timestamp} className="text-slate-400">{new Date(e.timestamp).toLocaleTimeString()}</time>
          <span>{e.message}</span></li>)}
      </ol>
    </section>}
    </details>}
  </div>;
}
