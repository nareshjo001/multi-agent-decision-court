import React, {useState} from 'react';
import {ArrowDown, Network} from 'lucide-react';
import {observations, readingLabel, roleName} from './ReviewTrace';
import {GraphData, ReviewState} from '../types';

type Props = {
  graph: GraphData; review?: ReviewState; selected: string;
  onSelect: (key: string) => void; onEvidence: (key: string, line?: number, snapshot?: string) => void;
  onEdit?: (key: string) => void; onVerdict: () => void;
};
const link = 'text-left text-sm text-indigo-200 underline underline-offset-4 hover:text-white';

export function DecisionGraphViewer({graph, review, selected, onSelect, onEvidence, onEdit, onVerdict}: Props) {
  const [type, filter] = useState('ALL');
  const [search, setSearch] = useState('');
  const nodes = new Map(graph.nodes.map(n => [n.id,n]));
  const types = ['ALL', ...new Set(graph.nodes.map(n => n.node_type))];
  const visible = graph.nodes.filter(n => (type === 'ALL' || type === n.node_type) &&
    (n.label + ' ' + n.id).toLowerCase().includes(search.toLowerCase()));
  const node = nodes.get(selected) || graph.nodes.find(n => n.node_type === 'CLAIM') || graph.nodes[0];
  if (!node) return <p>No graph nodes saved for this trial.</p>;
  const impact = review?.impact;
  const affected = new Set(impact?.baseline ? impact.affected : []);
  const edges = graph.edges.filter(e => [e.source,e.target].includes(node.id));
  const dependency = review?.obligations?.find(a => a.assumption_id === node.id);
  const row = review?.checks.find(c => c.target_id === node.id);
  const paths = review && row ? observations(review).filter(group =>
    group.roles.some(role => role.row.target_id === row.target_id)) : [];
  const selection = review?.selection?.[node.id];
  const dispute = review?.disputes?.find(d => d.target_id === node.id);
  const roles = Object.entries(review?.tasks || {}).filter(([,t]) => t.targets.includes(node.id) && t.status !== 'skipped');
  const limitations = [...row?.gaps || [], ...selection?.flags || [], ...selection?.gaps || []];
  const select = (id: string) => {
    onSelect(id);
    requestAnimationFrame(() => document.getElementById('node-heading')?.focus());
  };
  const neighbor = (key: string, relation: string, incoming: boolean) => {
    const other = nodes.get(key);
    const color = ['VIOLATES','CONTRADICTS'].includes(relation) ? 'text-rose-300' :
      ['SATISFIES','SUPPORTS'].includes(relation) ? 'text-emerald-300' : 'text-indigo-300';
    return <button onClick={() => select(key)} className="flex w-full flex-wrap items-center gap-3 rounded-lg border border-slate-700 bg-slate-950 p-3 text-left hover:border-indigo-400">
      <span className={'flex items-center gap-2 text-xs ' + color}>
        <ArrowDown size={14} className={incoming ? 'rotate-180' : ''} aria-label={incoming ? 'Incoming' : 'Outgoing'}/>
        <span>{relation}</span></span>
      {affected.has(key) && <span className="text-xs text-amber-200">Affected</span>}
      <span className="min-w-0 flex-1 basis-44 break-words text-sm">{other?.label || key}</span>
    </button>;
  };
  return <section className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="flex items-center gap-2 font-semibold"><Network size={18}/>Decision graph · {graph.nodes.length} nodes · {graph.edges.length} links</h2>
      {review?.label && <button className={link} onClick={onVerdict}>Back to recommendation</button>}
    </div>
    {review?.investigation && <p className="rounded-lg bg-indigo-950 p-3 text-sm">{review.investigation.summary}</p>}
    {impact?.baseline && <div className="space-y-2 rounded-lg bg-slate-900 p-3 text-sm">
      <h3>Affected paths · {impact.recomputed.length} rechecked · {impact.reused.length} reused</h3>
      {impact.recomputed.map(key => <button key={key} className="block break-words text-left text-amber-200 underline"
        onClick={() => select(key)}>
        {impact.paths.filter(p => p[1] === key).map(p => (nodes.get(p[0])?.properties?.reference || nodes.get(p[0])?.label || p[0]) + ' → ')}
        {nodes.get(key)?.label || key} → comparison and disputes → recommendation
      </button>)}
      {!impact.recomputed.length && <p>All previously verified inputs still match.</p>}
    </div>}
    <div className="flex flex-wrap gap-2">{types.map(t => <button key={t} aria-pressed={t === type}
      className="rounded-lg bg-slate-800 px-3 py-2 text-xs aria-pressed:bg-indigo-600" onClick={() => filter(t)}>{t}</button>)}</div>
    <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <div className="order-last min-w-0 rounded-xl border border-slate-800 p-3 lg:order-first">
        <input type="search" aria-label="Filter nodes" placeholder="Find a node or ID" value={search}
          onChange={e => setSearch(e.target.value)} className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-sm"/>
        <ul aria-label="Graph nodes" className="mt-2 max-h-72 space-y-2 overflow-y-auto p-1 lg:max-h-[34rem]">
          {visible.map(n => <li key={n.id}>
            <button aria-pressed={n.id === node.id} onClick={() => select(n.id)}
              className="w-full rounded-lg border border-slate-800 bg-slate-900 p-3 text-left hover:border-indigo-400 aria-pressed:border-indigo-400 aria-pressed:bg-indigo-950">
              <span className="block truncate font-mono text-xs text-indigo-300">{n.node_type} · {n.id.slice(-6)}</span>
              <span className="mt-1 break-words text-sm">{n.label}</span>
              {affected.has(n.id) && <span className="mr-2 text-xs text-amber-200">Affected</span>}
              {impact?.reused.includes(n.id) && <span className="mr-2 text-xs text-emerald-200">Reused</span>}
              {n.properties.status && <span className="ml-2 text-xs text-slate-400">{n.properties.status}</span>}
            </button>
          </li>)}
        </ul>
        {!visible.length && <p className="p-3 text-sm">No matching nodes.</p>}
      </div>
      <div className="min-w-0 space-y-4 break-words rounded-xl border border-slate-700 bg-slate-900 p-5 text-sm">
        <div className="rounded-lg border border-indigo-400/50 bg-indigo-500/10 p-4">
          <details className="break-all text-xs text-indigo-200"><summary>{node.node_type} · Identifier</summary>{node.id}</details>
          <h3 id="node-heading" tabIndex={-1} className="my-2 text-lg font-semibold">{node.label}</h3>
          {row && <p>{roleName(row)} · Proposal · {row.status} · {review?.label || 'Review incomplete'}</p>}
          {paths.map(({ref, roles}, i) => <div key={i} className="mt-3 space-y-2 rounded-lg bg-slate-950 p-3">
            <strong>{readingLabel(ref)}</strong>
            <button className={'block ' + link} onClick={() => onEvidence(ref.evidence_id, Number(ref.location.quote_line), ref.snapshot)}>
              {ref.location.path || ref.evidence_id} · line {ref.location.quote_line} · {ref.source_id?.slice(-8)} {ref.location.workload && ' · ' + ref.location.workload}
            </button>
            {roles.map(({row: target, result}) => <button key={target.target_id} aria-pressed={target.target_id === node.id}
              className={'block aria-pressed:font-bold ' + link} onClick={() => select(target.target_id)}>
              {roleName(target)} · {result} {target.label}{target.conflict && ' · conflicting evidence'}
            </button>)}
          </div>)}
          {review?.reason && <p className="mt-2 text-slate-300">{review.reason}</p>}
          {dependency && <div className="space-y-2 text-sm">
            <strong>Dependency · {dependency.status}</strong>
            <p>{dependency.reason}</p>
            {dependency.citation && <button className={link}
              onClick={() => onEvidence(dependency.citation!.evidence_id, dependency.citation!.line, dependency.citation!.snapshot)}>
              Open proof · line {dependency.citation.line} · {dependency.citation.quote}
            </button>}
          </div>}
          {node.node_type === 'EVIDENCE' && <button className={link} onClick={() => onEvidence(node.id)}>Open excerpt</button>}
        </div>
        {row && <div className="space-y-3">
          <h4 className="font-semibold">Evidence and coverage</h4>
          {!row.citations.length && <p className="text-amber-200">No verified reading for this target.</p>}
          {row.context?.map((note,i) => <button key={i} className={'block break-words ' + link}
            onClick={() => onEvidence(note.evidence_id, note.line, note.snapshot)}>
            {note.purpose === 'excluded' ? 'Excluded' : 'Context only'} · {note.purpose} · {note.reason} · {note.evidence_id} line {note.line} · {note.quote}</button>)}
          {!!row.citations.length && <details><summary>Individual evidence links</summary>
          {row.citations.map((ref,i) => <div key={i} className="rounded-lg bg-slate-950 p-3">
            <p className={['CONTRADICTS','VIOLATES'].includes(ref.relation) ? 'text-rose-300' : 'text-emerald-300'}>{ref.relation} · {ref.reason}</p>
            <blockquote className="my-2 border-l-2 border-indigo-400 pl-3">{ref.quote}</blockquote>
            <button className={link} onClick={() => onEvidence(ref.evidence_id, Number(ref.location.quote_line), ref.snapshot)}>
              Open {ref.location.path || ref.evidence_id} · line {ref.location.quote_line}</button>
          </div>)}
          </details>}
          {limitations.map((l,i) => <p key={i} className="text-amber-200">{l}</p>)}
          {dispute && <p className="rounded-lg border border-amber-300/30 p-3 text-amber-200">Dispute · {dispute.uncertainty || dispute.concession} · {dispute.stop}</p>}
          {!!roles.length && <p className="text-slate-300">Reviewers · {roles.map(([r]) => r.replace(/_/g,' ')).join(', ')}</p>}
          <details><summary className="cursor-pointer text-indigo-200">Agent inputs · {selection?.included?.length || 0} passages · {selection?.excluded?.length || 0} excluded</summary>
            {selection?.included?.map((s,i) => <button key={i} onClick={() => onEvidence(s.evidence_id,s.line_start)}
              className={'mt-2 block ' + link}>{s.path} · {s.line_start}–{s.line_end} · {s.path_taken}</button>)}
            {selection?.excluded?.map((s,i) => <p key={i}>{s.path} · {s.reason}</p>)}
          </details>
          {onEdit && <button className={link} onClick={() => onEdit(node.id)}>Correct inputs or source links in a new version</button>}
        </div>}
        {row?.kind === 'claim' && !!selection?.hard_ids?.length && <>
          <h4 className="font-semibold">Hard requirements in scope</h4>
          {selection.hard_ids.map(k => <div key={k}>{neighbor(k,'REQUIRES',false)}</div>)}
        </>}
        <h4 className="font-semibold">Connected nodes · {edges.length}</h4>
        <ul className="ml-2 border-l border-slate-600">{edges.map((e,i) => {
          const incoming = e.target === node.id;
          return <li className="flex items-center pb-2" key={i}><span className="w-4 border-t border-slate-600"/>
            {neighbor(incoming ? e.source : e.target,e.relation,incoming)}</li>;
        })}</ul>
      </div>
    </div>
  </section>;
}
