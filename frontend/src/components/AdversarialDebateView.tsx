import React from 'react';
import { ArgumentItem, CrossExamTurnItem, ReviewState } from '../types';
import { ShieldAlert, ShieldCheck, Swords, Scale, AlertOctagon, CheckCircle2 } from 'lucide-react';

import {recordedMode} from './ReviewTrace';

interface AdversarialDebateViewProps {
  proposal?: string;
  review?: ReviewState;
  onInspect: (id: string) => void;
  argumentsList: ArgumentItem[];
  crossExaminations: CrossExamTurnItem[];
}

export const AdversarialDebateView: React.FC<AdversarialDebateViewProps> = ({
  argumentsList, review, onInspect, proposal,
  crossExaminations,
}) => {
  const prosArgs = argumentsList.filter((a) => a.side === 'PROSECUTION');
  const defArgs = argumentsList.filter((a) => a.side === 'DEFENSE');

  return (
    <div className="space-y-5 [overflow-wrap:anywhere]">
      <h2 className="text-lg font-semibold">Objections and responses</h2>
      <p className="text-sm text-indigo-200">{review ? recordedMode(review) : 'No versioned evidence checks available'}</p>
      {review?.route === 'verified' && !review.challenge && <p>Local checks only. No optional challenge ran.</p>}
      {!review?.disputes?.length && <p>No paired objections recorded. See Decision for unresolved checks.</p>}
      {review?.disputes?.map(d => <div key={d.target_id} className="space-y-2 rounded-xl border border-slate-700 bg-slate-900 p-4">
        <button className="text-left font-semibold text-indigo-200 underline" onClick={() => onInspect(d.target_id)}>{d.label}</button>
        <p>Proposal · {proposal || 'Not recorded'}</p>
        <p>Objection · {d.objection || 'Not recorded'}</p>
        <p>Response · {d.response || 'Not recorded'}</p>
        <p className="text-sm">{d.concession} · {d.stop}</p>
        {d.uncertainty && <p className="text-sm text-amber-200">{d.uncertainty}</p>}
      </div>)}
      {(argumentsList.length > 0 || crossExaminations.length > 0) && <details>
      <summary>Original arguments and recorded checks</summary>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Prosecution Side */}
        <div className="bg-red-950/20 border border-red-500/30 rounded-2xl p-6 space-y-4">
          <div className="flex items-center gap-2 pb-3 border-b border-red-500/20">
            <ShieldAlert className="w-5 h-5 text-red-400" />
            <h3 className="text-base font-bold text-red-300">Objections</h3>
          </div>

          {prosArgs.length === 0 ? (
            <div className="text-center text-slate-500 py-8 text-xs font-mono">
              No saved objections.
            </div>
          ) : (
            <div className="space-y-3">
              {prosArgs.map((arg, idx) => (
                <div
                  key={idx}
                  className="bg-slate-950/80 border border-red-500/20 rounded-xl p-4 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <h4 className="text-sm font-semibold text-red-200">{arg.title}</h4>
                    <span className="text-[10px] font-mono text-red-400 bg-red-500/10 px-2 py-0.5 rounded border border-red-500/20">
                      {arg.target_claim_id && <button className="underline" onClick={() => onInspect(arg.target_claim_id!)}>View target</button>}
                    </span>
                  </div>
                  <p className="text-xs text-slate-300 leading-relaxed font-sans">{arg.statement}</p>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Defense Side */}
        <div className="bg-emerald-950/20 border border-emerald-500/30 rounded-2xl p-6 space-y-4">
          <div className="flex items-center gap-2 pb-3 border-b border-emerald-500/20">
            <ShieldCheck className="w-5 h-5 text-emerald-400" />
            <h3 className="text-base font-bold text-emerald-300">Responses</h3>
          </div>

          {defArgs.length === 0 ? (
            <div className="text-center text-slate-500 py-8 text-xs font-mono">
              No saved responses.
            </div>
          ) : (
            <div className="space-y-3">
              {defArgs.map((arg, idx) => (
                <div
                  key={idx}
                  className="bg-slate-950/80 border border-emerald-500/20 rounded-xl p-4 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <h4 className="text-sm font-semibold text-emerald-200">{arg.title}</h4>
                    <span className="text-[10px] font-mono text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded border border-emerald-500/20">
                      {arg.target_claim_id && <button className="underline" onClick={() => onInspect(arg.target_claim_id!)}>View target</button>}
                    </span>
                  </div>
                  <p className="text-xs text-slate-300 leading-relaxed font-sans">{arg.statement}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Cross-Examination Exchange Transcript */}
      <div className="bg-slate-900/80 border border-slate-800 rounded-2xl p-6 space-y-4">
        <div className="flex items-center justify-between pb-3 border-b border-slate-800">
          <div className="flex items-center gap-2">
            <Swords className="w-5 h-5 text-amber-400" />
            <h3 className="text-base font-bold text-white">Recorded comparisons</h3>
          </div>
          <span className="text-xs font-mono text-slate-500">Module 20 Dynamic Debate</span>
        </div>

        {crossExaminations.length === 0 ? (
          <div className="text-center text-slate-500 py-10 text-xs font-mono">
            No saved comparisons.
          </div>
        ) : (
          <div className="space-y-4">
            {crossExaminations.map((turn) => (
              <div
                key={turn.turn_id}
                className="bg-slate-950/70 border border-slate-800 rounded-xl p-5 space-y-3"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-bold font-mono text-indigo-400">
                      Round {turn.round_number}
                    </span>
                    <span className="text-xs text-slate-400 font-mono">
                      <button className="break-all text-amber-200 underline" onClick={() => onInspect(turn.target_claim_id)}>Inspect target · {turn.target_claim_id}</button>
                    </span>
                  </div>
                  <span
                    className={`text-[10px] font-mono px-2.5 py-0.5 rounded-full border ${
                      turn.resolution_state === 'RESOLVED'
                        ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
                        : 'bg-amber-500/10 text-amber-400 border-amber-500/30'
                    }`}
                  >
                    Status: {turn.resolution_state}
                  </span>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                  <div className="p-3 bg-red-950/30 border border-red-500/20 rounded-lg">
                    <span className="font-bold text-red-400 block mb-1">Prosecution Challenge:</span>
                    <p className="text-slate-200">{turn.challenge}</p>
                  </div>

                  <div className="p-3 bg-emerald-950/30 border border-emerald-500/20 rounded-lg">
                    <span className="font-bold text-emerald-400 block mb-1">Defense Rebuttal:</span>
                    <p className="text-slate-200">{turn.defense_response}</p>
                  </div>
                </div>

                {turn.unresolved_uncertainty && (
                  <div className="p-2.5 bg-amber-500/10 border border-amber-500/20 rounded-lg text-xs font-mono text-amber-300">
                    <span className="font-bold">Unresolved Empirical Gap:</span> {turn.unresolved_uncertainty}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
      </details>}
    </div>
  );
};
