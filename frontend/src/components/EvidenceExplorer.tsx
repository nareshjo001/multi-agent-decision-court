import React, { useState } from 'react';
import { EvidenceItem } from '../types';
import { apiClient } from '../api/client';
import { actionStyle, inputStyle } from './DraftFields';

export function Excerpt({ item, focus }: {item: EvidenceItem; focus?: {line?: number}}) {
  const m = item.metadata;
  return <details open={focus ? true : undefined} className="rounded-xl border border-slate-700 bg-slate-950 p-4 text-sm">
    <summary className="cursor-pointer break-words font-medium text-indigo-300">{item.source_reference}</summary>
    <p className="mt-3 text-slate-400">{item.provenance_reason}</p>
    <dl className="my-3 grid gap-2 text-xs text-slate-300 sm:grid-cols-2">
      {Object.entries({ excerpt: item.evidence_id, source: m?.source_id, origin: m?.origin, revision: m?.revision,
        snapshot: m?.snapshot, observed: m?.observed_at || 'Unknown', uploaded: item.timestamp,
        workload: m?.workload, environment: m?.environment, window: m?.time_window, units: m?.units,
        methodology: m?.methodology, percentile: m?.percentile }).map(([key, value]) => value && <div key={key}>
          <dt className="uppercase text-slate-500">{key}</dt><dd className="break-all">{value}</dd>
        </div>)}
    </dl>
    {m?.limitations?.map((note: string) => <p key={note} className="text-xs text-amber-300">{note}</p>)}
    <pre className="mt-3 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{item.content.split('\n').map((text,i) =>
      focus?.line === (m?.line_start || 1) + i ? <mark key={i} className="bg-amber-200">{text}{'\n'}</mark> : text + '\n')}</pre>
  </details>;
}

type Preview = {version: number; snapshot: string; excerpts: EvidenceItem[]};

export function EvidenceExplorer({caseId, version, evidence, onEvidenceUploaded, onReview, readOnly, focus, onBack}: {
  onReview: (id:string) => void;
  readOnly?: boolean; focus?: {id: string; line?: number; snapshot?: string}; onBack: () => void;
  caseId: string; version: number; evidence: EvidenceItem[]; onEvidenceUploaded: () => void;
}) {
  const [added, setAdded] = useState<string[]>([]);
  const [replacement, setReplacement] = useState('');
  const [origin, setOrigin] = useState('file');
  const [file, setFile] = useState<File>();
  const [text, setText] = useState('');
  const [info, setInfo] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const field = (key: string, title: string) => <label key={key} className="text-sm text-slate-300">{title}
    <input className={inputStyle} value={info[key] || ''} onChange={e => setInfo({...info, [key]: e.target.value})}/>
  </label>;
  async function send(ev: React.FormEvent) {
    ev.preventDefault();
    const input = origin === 'file' || (origin === 'measurement' && file) ? file : new File([text], origin + '.txt', {type: 'text/plain'});
    if (!input) return;
    if (input.size > 2097152) { setMessage('Excluded locally. Select a file up to 2 MiB.'); return; }
    setBusy(true);
    setMessage('');
    try {
      const metadata = origin === 'measurement' ? {...info, path: undefined, origin} :
        {origin, revision: info.revision, path: origin === 'file' ? info.path || input.name : undefined};
      const result = await apiClient.uploadDocument(caseId, input, metadata, preview, replacement || undefined, version);
      if (preview) {
        setPreview(undefined);
        setAdded(result.added_ids || []);
        setReplacement(''); setFile(undefined); setText(''); setInfo({});
        setMessage('Added to the draft. Review the selection before starting.');
        onEvidenceUploaded();
      } else setPreview(result);
    } catch (e: any) {
      setMessage('Excluded. ' + String(e.response?.data?.detail || 'Could not read source.'));
      setPreview(undefined);
    } finally { setBusy(false); }
  }
  const previous = [...evidence].reverse().find(e => e.metadata?.origin === 'measurement' &&
    (e.metadata.environment || e.metadata.time_window || e.metadata.methodology));
  const reuse = previous?.metadata;
  const selected = evidence.find(e => {
    if (e.evidence_id !== focus?.id || (focus.snapshot && focus.snapshot !== e.metadata?.snapshot)) return false;
    if (focus.line === undefined) return true;
    const offset = focus.line - (e.metadata?.line_start || 1);
    return offset >= 0 && offset < e.content.split('\n').length;
  });
  React.useEffect(() => {
    if (focus) {
      document.querySelector<HTMLButtonElement>('#focused-source button')?.focus({preventScroll:true});
      document.querySelector('#focused-source mark')?.scrollIntoView({block:'center'});
    }
  }, [focus]);
  if (focus) return <section id="focused-source" className="space-y-4">
    <button className="text-indigo-200 underline" onClick={onBack}>Back to selected node</button>
    {selected ? <Excerpt item={selected} focus={focus}/> : <p>Excerpt unavailable in this version.</p>}
  </section>;
  return <div className="space-y-5">
    {!readOnly && <form onSubmit={send} className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-6">
      <h2 className="text-xl font-bold">Add a selected source</h2>
      <p className="text-sm text-slate-400">Use source code, manifests, README, configuration excerpts, PDF, DOCX, TXT or JSON. Remove credentials first. Up to 2 MiB per file and 8 MiB per case.</p>
      <fieldset disabled={busy || !!preview} className="space-y-4">
        {evidence.length > 0 && <label className="block text-sm">Update the evidence
          <select className={inputStyle} value={replacement} onChange={e => setReplacement(e.target.value)}>
            <option value="">Add a separate source</option>
            {evidence.map(e => <option key={e.evidence_id} value={e.evidence_id}>Replace {e.evidence_id} · {e.source_reference}</option>)}
          </select>
          {replacement ? 'Provide one corrected excerpt and its conditions below. Confirm the new version and its claim links before review.' :
            'To withdraw an excerpt, deselect it in the draft and confirm a new version.'}
        </label>}
        <label className="block text-sm">Source type<select className={inputStyle} value={origin}
          onChange={e => {setOrigin(e.target.value); setFile(undefined); setInfo({}); setText(''); setMessage('');}}>
          <option value="file">Selected file</option><option value="paste">Pasted excerpt</option><option value="measurement">Measurement</option>
        </select></label>
        {origin === 'file' ? <>
          <input aria-label="Select source file" className="block max-w-full text-sm" type="file" required onChange={e => setFile(e.target.files?.[0])}/>
          {field('path', 'Relative path including filename · defaults to filename')}
        </> : origin === 'measurement' && file ? <div>{file.name} <button type="button" className="underline" onClick={() => setFile(undefined)}>Use pasted text instead</button></div> :
          <label className="block text-sm">Exact excerpt<textarea className={inputStyle} rows={5} required value={text} onChange={e => setText(e.target.value)}/></label>}
        {origin === 'measurement' && !file && !text && <label className="block text-sm">Or upload a measurement report
          <input type="file" className="block" onChange={e => setFile(e.target.files?.[0])}/>
        </label>}
        {field('revision', 'Reviewed revision · a snapshot is recorded automatically')}
        {origin === 'measurement' && reuse && <div className="break-words rounded-lg bg-slate-950 p-3 text-sm">
          <p>Previous conditions · {reuse.revision || previous?.source_reference} · {[reuse.environment, reuse.time_window, reuse.methodology].filter(Boolean).join(' · ')}</p>
          <button type="button" className="text-indigo-200 underline" onClick={() => setInfo(current => ({
            ...current, environment: current.environment || reuse.environment || '',
            time_window: current.time_window || reuse.time_window || '',
            methodology: current.methodology || reuse.methodology || ''
          }))}>Copy common conditions into blank fields</button>
          <p>Check the copied values. Enter workload, units, date and revision for this source.</p>
        </div>}
        {origin === 'measurement' && <div className="grid gap-3 sm:grid-cols-2">
          {field('workload','Workload')}{field('environment','Environment')}{field('time_window','Time window')}{field('methodology','Test method')}
          {field('units','Units')}{field('percentile','Percentile')}{field('observed_at','Observation date and time')}
          {field('valid_until','Valid through (optional YYYY-MM-DD)')}
        </div>}
      </fieldset>
      {preview && <>
        <p className="text-sm text-emerald-300">{preview.excerpts.length} usable excerpts · preview only</p>
        {preview.excerpts.map(e => <Excerpt key={e.evidence_id} item={e}/>)}
        <button type="button" className="mr-4 text-sm" disabled={busy} onClick={() => setPreview(undefined)}>Cancel preview</button>
      </>}
      <button className={actionStyle} disabled={busy}>{busy ? 'Checking…' : preview ? 'Add to draft' : 'Preview source'}</button>
      {!preview && added.map(id => evidence.find(e => e.evidence_id === id)).map(e => e &&
        <button type="button" key={e.evidence_id} className="ml-3 break-words text-sm text-indigo-200 underline"
          onClick={() => onReview(e.evidence_id)}>Review this excerpt · {e.source_reference}</button>)}
      {message && <p role="status" className="text-sm text-amber-300">{message}</p>}
    </form>}
    <h3 className="font-semibold">Saved excerpts · {evidence.length}</h3>
    {evidence.map(e => <Excerpt key={e.evidence_id} item={e}/>)}
  </div>;
}
