import React, {useEffect, useState} from 'react';
import {apiClient} from '../api/client';
import {CaseResponse, DraftInput, ObservationPreview} from '../types';

type Judgment = {key:string; option:string; criterion:string; stance:string; reason:string};
export type Edits = {
  readings: {key:string; option:string}[];
  judgments: Judgment[];
  definitions: Record<string,string>;
};
const control = 'rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-slate-100 min-w-0 max-w-full';
const empty: Edits = {readings:[], judgments:[], definitions:{}};

export function ObservationReview({item, draft, included, onChange}: {
  item: CaseResponse; draft:DraftInput; included:string[];
  onChange:(value:Edits)=>void;
}) {
  const request = JSON.stringify({draft, included});
  const [response, setResponse] = useState<{request:string; result?:ObservationPreview; error?:string}>();
  const [chosen, setChosen] = useState<Record<string,string>>({});
  const [notes, setNotes] = useState<Judgment[]>([]);
  const [scopes, setScopes] = useState<Record<string,string>>({});
  const [accepted, setAccepted] = useState<string[]>([]);
  const preview = response?.request === request ? response.result : undefined;
  const version = item.version;
  const id = item.case_id;
  useEffect(() => {
    let active = true;
    onChange(empty);
    const timer = setTimeout(() => {
      apiClient.observations(id, version, JSON.parse(request)).then(result => {
        if (active) setResponse({request, result});
      }).catch(error => {
        if (active) setResponse({request, error:String(error.response?.data?.detail || 'Preview unavailable')});
      });
    }, 240);
    return () => { active = false; clearTimeout(timer); };
  }, [id, version, request, onChange]);

  const source = (eid:string) => item.data.evidence.find(e => e.evidence_id === eid)?.metadata;
  const signature = JSON.stringify([included, draft.current_system, draft.proposed_decision, draft.alternatives, draft.workload]);
  useEffect(() => { setScopes({}); setNotes([]); setAccepted([]); setChosen({}); }, [signature]);
  useEffect(() => {
    if (!preview) return;
    const readings = preview.readings.filter(r => accepted.includes(r.key))
      .map(r => ({key:r.key, option:r.option || chosen[r.key]}));
    const judgments = notes.filter(n => preview.manual.includes(n.criterion) && preview.lines.some(l => l.key === n.key));
    const definitions = Object.fromEntries(preview.definitions.filter(m => scopes[m]?.trim()).map(m => [m, scopes[m]]));
    onChange({readings, judgments, definitions});
  }, [preview, scopes, accepted, notes, chosen, onChange]);

  if (!preview) return <p className="text-sm text-amber-200">{response?.request === request ? response.error : 'Checking supported requirements…'}</p>;
  const {options, lines, readings, definitions, skipped, manual, checks} = preview;
  if (!Object.keys(checks).length) return null;
  const label = (option:string) => option === 'Current' ? draft.current_system || 'Current' :
    option === 'Proposal' ? draft.proposed_decision || 'Proposal' : option;
  const optionList = options.map(name => <option key={name} value={name}>{label(name)}</option>);
  const groups = [...new Set(readings.map(r => r.evidence_id + ':' + r.line))];
  return <section className="space-y-4 rounded-xl border border-indigo-400/40 p-4 text-sm">
    <h3 className="font-semibold text-indigo-200">Check measurements before review</h3>
    {Object.entries(checks).map(([name, status]) => <p key={name}>{name} · {status}</p>)}
    {definitions.map(metric => <label className="block" key={metric}>Confirm shared scope · {metric}
      <span className="block text-slate-300">{metric.endsWith('per release') ? 'Name the operation and what counts as one release.' :
        metric.includes('week') ? 'Name the service and matching week. A monthly total cannot establish a weekly rate.' :
          'Describe the failure, recovery endpoint and sample. Keep averages and single drills separate.'}
        {' '}Only enter a definition if every included reading of this metric uses it.</span>
      <input className={control + ' block w-full mt-2'} minLength={8} maxLength={240}
        placeholder="Leave blank if the conditions differ" value={scopes[metric] || ''}
        onChange={e => setScopes({...scopes,[metric]:e.target.value})}/>
    </label>)}
    {!!readings.length && <p>Review each highlighted value and its option. Only checked readings enter verification.
      Missing a measurement? Add a dated source in Evidence &amp; Documents. Unresolved competing observations can block approval.</p>}
    {groups.map(group => {
      const rows = readings.filter(r => r.evidence_id + ':' + r.line === group);
      const first = rows[0], meta = source(first.evidence_id);
      return <fieldset key={group} className="space-y-3 rounded-lg bg-slate-950/70 p-4">
        <legend className="text-indigo-200">{first.source} · line {first.line}</legend>
        <p className="text-xs text-slate-300">Reviewer-supplied conditions · {[meta?.environment, meta?.workload, meta?.time_window, meta?.methodology, meta?.observed_at].filter(Boolean).join(' · ')}</p>
        <p className="leading-relaxed">{rows.map((r,i) => <React.Fragment key={r.key}>
          {Array.from(first.quote).slice(i ? rows[i-1].end : 0,r.start).join("")}<mark className="bg-indigo-800 text-white">{r.raw}</mark>
        </React.Fragment>)}{Array.from(first.quote).slice(rows[rows.length-1].end).join("")}</p>
        {meta?.origin !== 'measurement' && <p className="text-amber-200">Add this report as a Measurement with the test conditions to confirm readings.</p>}
        {rows.map(r => <div key={r.key} className="flex flex-wrap items-center gap-3 border-t border-slate-800 pt-2">
          {!r.option && <select aria-label={'Identify option for ' + r.raw} className={control}
            value={chosen[r.key] || ''} onChange={e => {setChosen({...chosen,[r.key]:e.target.value}); setAccepted(accepted.filter(k => k !== r.key));}}>
            <option value="">Which option?</option>{optionList}</select>}
          <label className="flex items-center gap-2"><input type="checkbox" disabled={meta?.origin !== 'measurement' || !(r.option || chosen[r.key])}
            checked={accepted.includes(r.key)} onChange={e => setAccepted(e.target.checked ? [...accepted,r.key] : accepted.filter(k => k !== r.key))}/>
            {r.option && label(r.option) + ' · '}{r.metric} · {r.raw}{r.normalized.toLowerCase() !== r.raw.toLowerCase() && ' → ' + r.normalized}</label>
        </div>)}
      </fieldset>;
    })}
    {skipped.map(text => <p key={text} className="text-amber-200">{text}</p>)}
    {!!lines.length && manual.map(criterion => <details key={criterion} className="space-y-3">
      <summary className="cursor-pointer text-indigo-200">Reviewer judgment · {criterion}</summary>
      <p>Attribute each judgment to a source line. Leave it open if the evidence is unclear.</p>
      {options.map(option => {
        const row = notes.find(n => n.criterion === criterion && n.option === option);
        function change(patch:Partial<Judgment>) {
          const next = {criterion, option, key:'', reason:'', stance:'', ...row, ...patch};
          setNotes([...notes.filter(n => n !== row), ...(next.stance ? [next] : [])]);
        }
        return <div key={option} className="grid gap-2">
          <label>{label(option)} <select className={control} value={row?.stance || ''} onChange={e => change({stance:e.target.value})}>
            <option value="">Unknown</option><option value="supports">Supports</option>
            <option value="opposes">Opposes</option><option value="disputed">Disputed</option>
          </select></label>
          {row && <>
            <select aria-label={'Source for ' + option} required className={control} value={row.key} onChange={e => change({key:e.target.value})}>
              <option value="">Select a source line</option>
              {lines.map(l => <option key={l.key} value={l.key}>{l.source} · line {l.line} · {l.quote}</option>)}
            </select>
            <textarea required minLength={8} maxLength={500} aria-label={'Reason for ' + option} placeholder="Explain the trade-off and its scope"
              className={control} value={row.reason} onChange={e => change({reason:e.target.value})}/>
          </>}
        </div>;
      })}
    </details>)}
  </section>;
}
