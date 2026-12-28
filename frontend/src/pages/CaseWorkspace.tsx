import React, { useEffect, useRef, useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import { ProviderBanner, ReviewDraft } from '../components/DraftFields';
import { ReviewTrace } from '../components/ReviewTrace';
import {ProviderScope, CaseResponse, Trial, AuditEntry, CourtEvent} from '../types';
import { apiClient } from '../api/client';
import { LiveCourtRoom } from '../components/LiveCourtRoom';
import { DecisionGraphViewer } from '../components/DecisionGraphViewer';
import { EvidenceExplorer } from '../components/EvidenceExplorer';
import { AdversarialDebateView } from '../components/AdversarialDebateView';
import { VerdictDashboard } from '../components/VerdictDashboard';
import { WhatIfSandbox } from '../components/WhatIfSandbox';
import {
  Gavel,
  Network,
  FileText,
  Swords,
  Sliders,
  Award,
  ArrowLeft,
  Activity,
  Layers,
  History,
} from 'lucide-react';

export function CaseWorkspace() {
  const {caseId} = useParams();
  return caseId ? <Workspace key={caseId} id={caseId}/> : null;
}

type HistoryData = Awaited<ReturnType<typeof apiClient.history>>;
type Loaded = {current: CaseResponse; history: HistoryData; scope: ProviderScope; trial?: Trial; audit: AuditEntry[]};

function Workspace({id}: {id: string}) {
  const [loaded, setLoaded] = useState<Loaded>();
  const runOffset = useRef(0);
  const [moreAudit, setMoreAudit] = useState(false);
  const [adopted, setAdopted] = useState(0);
  const [choice, setChoice] = useState('');
  const [view, setTab] = useState('');
  const [target, setTarget] = useState('');
  const [source, setSource] = useState<{id: string; line?: number; snapshot?: string}>();
  const [events, setEvents] = useState<CourtEvent[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [full, setFull] = useState(false);
  const [starting, setStarting] = useState(false);
  const [connection, setConnection] = useState('');
  const generation = useRef(0);
  const pending = useRef(false);
  const content = useRef<HTMLDivElement>(null);

  const refresh = React.useCallback(async (selection = '', retry = true): Promise<void> => {
    const request = ++generation.current;
    try {
      const [current, history, health, audit] = await Promise.all([
        apiClient.getCase(id), apiClient.history(id), apiClient.getHealth(), apiClient.getAuditLogs(id),
      ]);
      if (history.version !== current.version || history.state !== current.state) {
        if (retry) return await refresh(selection, false);
        throw new Error('Case changed during load');
      }
      const latest = history.runs[0];
      const key = selection || (latest?.version === current.version ? latest.run_id : '');
      const trial = key && !selection.startsWith('legacy:') ? await apiClient.trial(id, key) : undefined;
      if (request !== generation.current) return;
      if (trial && (trial.case_id !== id || trial.run_id !== key)) throw new Error();
      if (trial && !selection && trial.status !== latest?.status) {
        // A run finished between the summary and snapshot reads.
        if (retry) return await refresh(selection, false);
        throw new Error('Trial changed during load');
      }
      runOffset.current = history.runs.length;
      if (selection && trial && !history.runs.some(row => row.run_id === selection)) {
        history.runs.push(trial);
      }
      setMoreAudit(audit.length === 50);
      setLoaded({current, history, scope: health.provider_scope, trial, audit});
      setError('');
      setEvents(trial?.snapshot.events || []);
    } catch {
      if (request === generation.current) setError('Could not load this case and its saved trial.');
    }
  }, [id]);

  useEffect(() => {
    // Skip obsolete mounts before starting history, audit and snapshot requests.
    const active = ++generation.current;
    queueMicrotask(() => { if (active === generation.current) void refresh(choice); });
    return () => { ++generation.current; };
  }, [choice, refresh]);

  const runningId = loaded?.trial?.status === 'RUNNING' ? loaded.trial.run_id : '';
  useEffect(() => {
    if (!runningId) return;
    let closed = false, cursor = 0, retry = 0, socket: WebSocket | undefined;
    const connect = () => {
      if (closed) return;
      setConnection(cursor ? 'Reconnecting' : 'Connecting');
      socket = apiClient.events(id, runningId, cursor);
      socket.onopen = () => setConnection('Connected');
      socket.onmessage = msg => {
        if (closed) return;
        const event: CourtEvent = JSON.parse(msg.data);
        if (event.case_id !== id || event.run_id !== runningId || event.sequence <= cursor) return;
        if (event.sequence !== cursor + 1) { socket?.close(); return; }
        cursor = event.sequence;
        setEvents(previous => previous.some(e => e.sequence === event.sequence) ? previous : [...previous, event]);
        if (['VERDICT_READY','FAILED','INCOMPLETE','CANCELLED'].includes(event.phase)) void refresh(choice);
      };
      socket.onclose = () => {
        if (closed) return;
        setConnection('Reconnecting to saved events');
        retry = window.setTimeout(connect, 650);
      };
    };
    connect();
    const timer = window.setInterval(async () => {
      try {
        const latest = await apiClient.trial(id, runningId);
        if (closed) return;
        if (latest.status !== 'RUNNING') void refresh(choice);
        else if (socket?.readyState !== WebSocket.OPEN) setEvents(latest.snapshot.events || []);
      } catch { if (!closed) setConnection('Checking connection…'); }
    }, 4000);
    return () => {
      closed = true;
      window.clearInterval(timer);
      window.clearTimeout(retry);
      socket?.close();
    };
  }, [id, runningId, choice, refresh]);

  const start = async (challengeVersion?: number) => {
    if (pending.current || runningId || choice) return;
    pending.current = true;
    setStarting(true);
    setTab('');
    setNotice('');
    setEvents([]);
    // The existing start endpoint returns the final result. Discover its saved run while it runs.
    const timer = window.setInterval(async () => {
      try {
        const latest = (await apiClient.history(id)).runs[0];
        if (pending.current && latest?.status === 'RUNNING') {
          window.clearInterval(timer);
          await refresh();
        }
      } catch { /* The final refresh also covers a transient connection failure. */ }
    }, 250);
    try {
      await apiClient.startCourt(id, full, challengeVersion);
      setFull(false);
    } catch {
      setNotice('The trial could not finish normally. Check its saved status before retrying.');
    } finally {
      window.clearInterval(timer);
      pending.current = false;
      await refresh();
      setStarting(false);
    }
  };

  async function older(kind: 'runs' | 'audit') {
    if (!loaded) return;
    const request = generation.current;
    try {
      if (kind === 'audit') {
        const prior = await apiClient.getAuditLogs(id, loaded.audit[0]?.id);
        if (generation.current !== request) return;
        setMoreAudit(prior.length === 50);
        setLoaded(old => old === loaded ? {...old, audit:[...prior, ...old.audit]} : old);
      } else {
        const history = loaded.history;
        const offset = runOffset.current;
        const page = await apiClient.history(id, offset);
        if (generation.current !== request) return;
        if (page.version !== history.version) return void refresh(choice);
        runOffset.current = offset + page.runs.length;
        setLoaded(old => old === loaded ? {...old, history: {...history, has_more:page.has_more,
          runs:[...history.runs, ...page.runs.filter(r => !history.runs.some(x => x.run_id === r.run_id))]}} : old);
      }
    } catch {setNotice('Could not load older history. Retry or refresh.');}
  }

  function navigate(next: string) {
    setTab(next);
    requestAnimationFrame(() => {
      content.current?.focus({preventScroll:true});
      content.current?.scrollIntoView({block:'start'});
    });
  }

  function inspect(key: string) {
    setTarget(key);
    navigate('graph');
  }

  function choose(value: string) {
    setNotice('');
    setTarget('');
    setSource(undefined);
    setChoice(value);
    setLoaded(undefined);
    ++generation.current;
    setTab('');
  }

  if (error) return <div role="alert" className="mx-auto max-w-4xl space-x-4 p-8 text-amber-200">
    {error} <button className="underline" onClick={() => void refresh(choice)}>Retry case</button>
    <Link to="/">Back to Portfolio</Link>
  </div>;
  if (!loaded) return <p className="p-10 text-center" role="status">Loading case…</p>;

  const {current, history, trial, scope, audit} = loaded;
  const legacy = history.legacy_verdicts.find(v => 'legacy:' + v.verdict_id === choice);
  const archived = !!choice;
  const running = !!runningId || starting;
  const snapshot = starting && !runningId ? undefined : trial?.snapshot;
  const verdict = snapshot?.verdict || legacy?.verdict;
  const review = verdict?.review || snapshot?.review;
  const data = trial?.input ?? current.data;
  const savedPolicy = review?.dependencies?.rules?.policy;
  const olderWorkloadCheck = !savedPolicy || /^scoped-observations-[1-6]$/.test(savedPolicy);
  const confirmed = ['verified','challenge'].includes(current.data.review_mode || '') && current.data.confirmed && current.data.provider_scope &&
    (Object.keys(scope) as (keyof ProviderScope)[]).every(key => current.data.provider_scope?.[key] === scope[key]);
  const tab = view || (running ? 'court' : legacy || trial?.status === 'COMPLETED' ? 'verdict'
    : trial || confirmed ? 'court' : 'draft');
  const showDraft = !archived && !running && (tab === 'draft' || (tab === 'court' && !confirmed && !trial));
  const graph = snapshot?.graph_data ?? (!archived ? current.graph : undefined);
  const editable = !running && !archived;
  const tabs = [
    {id: verdict || snapshot?.review ? 'verdict' : 'court', label:'Decision', icon:Award},
    {id: graph ? 'graph' : 'evidence', label:'Evidence & graph', icon:Network},
    {id:'whatif', label:'What changed', icon:Sliders},
  ];
  const tools = [
    {id:'draft', label:'Review draft', icon:FileText},
    {id:'court', label:'Review progress', icon:Gavel},
    {id:'evidence', label:'Evidence & Documents', icon:FileText},
    {id:'debate', label:'Objections and responses', icon:Swords},
  ];
  const currentRun = history.runs[0]?.version === current.version ? history.runs[0] : undefined;
  const visibleAudit = archived ? audit.filter(a => trial && (a.details.run_id === trial.run_id ||
    (!a.details.run_id && a.details.version === trial.version))) : audit;
  return <div className="mx-auto max-w-7xl space-y-5 px-4 py-7 sm:px-6">
    <Link to="/" className="inline-flex items-center gap-2 text-sm text-slate-300"><ArrowLeft size={15}/>Back to Portfolio</Link>
    <header className="flex flex-wrap items-center justify-between gap-5 rounded-2xl border border-slate-800 bg-slate-900 p-5">
      <div className="min-w-0 flex-1 basis-72">
        <p className="text-xs font-medium uppercase tracking-wider text-indigo-300">
          Version {trial?.version ?? legacy?.version ?? current.version} · {archived ? 'Read only · ' + (trial?.status || 'Legacy') : current.state}
        </p>
        <h1 className="mt-2 break-words text-2xl font-bold">{legacy ? 'Historical decision' : data.title}</h1>
        {!legacy && data.title !== data.proposed_decision && <p className="mt-1 break-words text-sm text-slate-300">{data.proposed_decision}</p>}
        {verdict && !running && <div className="mt-2 space-y-1 break-words text-sm">
          <p>Recommended by the app · {review?.selected_option || review?.label || verdict.verdict}</p>
          <p className="text-indigo-200">Reviewer decision · {trial?.human_review ?
            trial.human_review.action + ' · ' + (trial.human_review.override_reason || trial.human_review.meaning) :
            legacy ? 'Unknown for this historical record' : 'None recorded'}</p>
        </div>}
        <details className="mt-2 break-all text-xs text-slate-400"><summary>Case identifier</summary>{id}</details>
      </div>
      <label className="min-w-0 max-w-full text-sm text-slate-300">Run history
        <select className="mt-1 block w-full max-w-xs rounded-lg border border-slate-700 bg-slate-950 p-2"
          disabled={starting} value={choice} onChange={e => choose(e.target.value)}>
          <option value="">Current · v{current.version} · {currentRun?.run_id || 'Draft'}</option>
          {history.runs.filter(r => r.run_id !== currentRun?.run_id).map(r =>
            <option key={r.run_id} value={r.run_id}>v{r.version} · {r.status} · {r.run_id}</option>)}
          {history.legacy_verdicts.map(v => <option key={v.verdict_id} value={'legacy:' + v.verdict_id}>Legacy · {v.verdict_id}</option>)}
        </select>
      </label>
      {history.has_more && <button className="text-sm text-indigo-200 underline" onClick={() => void older('runs')}>Older runs</button>}
    </header>
    {archived && <p className="text-sm text-amber-200">Viewing saved history. <button className="underline" onClick={() => choose('')}>Return to current case</button></p>}
    {verdict && olderWorkloadCheck && !running && !showDraft &&
      <aside className="rounded-lg border border-amber-400/50 p-3 text-sm text-amber-100">
        Historical assessment. {savedPolicy ? 'This run predates workload heading checks.' :
          'The workload verification policy for this run is unknown.'} Review the source conditions again before relying on this record.{' '}
        {archived ? <button className="underline" onClick={() => choose('')}>Return to current version</button> :
          <button className="underline" onClick={() => navigate('draft')}>Review inputs for a new version</button>}
      </aside>}
    {!showDraft && !legacy && !verdict && <ProviderBanner scope={trial && data.provider_scope?.mode ? data.provider_scope : scope}/>}
    {!legacy && !!data.exclusions?.length && <details className="break-words text-sm text-amber-300">
      <summary className="cursor-pointer">Excluded material cannot support this decision · {data.exclusions.length} exclusions</summary>
      <ul>{data.exclusions.map((item,i) => <li className="mt-1" key={i}>{item}</li>)}</ul>
    </details>}
    {(notice || trial?.cause) && <p role="status" className="text-sm text-amber-200">{notice} {trial?.cause}</p>}
    <nav aria-label="Case views" className="flex flex-wrap gap-1 border-b border-slate-800">
      {tabs.map(({id:key,label,icon:Icon}) => <button key={label} aria-pressed={showDraft ? key === 'draft' : key === tab}
        onClick={() => {setSource(undefined); setTab(key);}}
        className="flex items-center gap-2 rounded-t-lg border-b-2 border-transparent px-3 py-3 text-xs text-slate-300 hover:bg-slate-900 aria-pressed:border-indigo-400 aria-pressed:bg-indigo-500/10 aria-pressed:text-indigo-200">
        <Icon size={15}/>{label}</button>)}
    </nav>
    <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-400">
      {tools.map(({id:key,label,icon:Icon}) => <button key={key}
        className="inline-flex items-center gap-1 hover:text-white aria-pressed:text-indigo-200"
        aria-pressed={showDraft ? key === 'draft' : key === tab}
        onClick={() => {setSource(undefined); navigate(key);}}><Icon size={13}/>{label}</button>)}
    </div>
    <div tabIndex={-1} ref={content} className="space-y-4 scroll-mt-24">
      {editable && <div hidden={!showDraft}>
        <ReviewDraft active={showDraft} key={id + JSON.stringify(scope) + adopted} item={current} scope={scope}
          onConfirmed={() => { setNotice(''); setTarget(''); setTab(''); void refresh(); }}/>
      </div>}
      {tab === 'draft' && !editable && (trial ? <section className="space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-5">
        <h2 className="text-lg font-semibold">Saved inputs · Version {trial.version}</h2>
        <p className="text-sm text-slate-300">Read only. This trial used the following decision fields and approved excerpts.</p>
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          {Object.entries({Problem:data.problem, Proposal:data.proposed_decision, 'Current system':data.current_system,
            Workload:data.workload, Target:data.target_metric, Units:data.units, Context:data.context,
            Requirements:data.requirements?.map(r => (r.is_critical ? 'Hard · ' : '') + r.description),
            Constraints:data.constraints?.map(r => r.description), Assumptions:data.assumptions?.map(a => a.statement),
            Alternatives:data.alternatives?.map(a => a.title), Gaps:data.known_gaps}).map(([label,value]) =>
            <div className="break-words" key={label}><dt className="text-indigo-300">{label}</dt>
              <dd>{(Array.isArray(value) ? value.join(' · ') : value) || 'Unspecified'}</dd></div>)}
        </dl>
        {data.claims.map(c => <button key={c.claim_id} className="block text-left text-indigo-200 underline"
          onClick={() => inspect(c.claim_id)}>{c.statement}</button>)}
        <button className="text-indigo-200 underline" onClick={() => navigate('evidence')}>Approved excerpts · {data.evidence.length}</button>
      </section> : <p>Saved inputs are unavailable for this attempt.</p>)}
      {tab === 'court' && !showDraft && editable && data.review_mode !== 'challenge' && history.latest_completed_run_id &&
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={full}
          onChange={e => setFull(e.target.checked)}/>Recheck every target on the next trial</label>}
      {tab === 'court' && !showDraft && <LiveCourtRoom state={running ? 'ANALYZING' : current.state} saved={!!trial} caseId={id}
        route={data.review_mode} events={events} review={review} connection={runningId ? connection : ''} archived={archived}
        onStartCourt={() => void start()} isRunning={running}/>}
      {tab === 'graph' && (graph ? <>
        <DecisionGraphViewer key={trial?.run_id || current.version} graph={graph} selected={target} review={review}
          onSelect={setTarget} onEvidence={(key,line,snapshot) => { setSource({id:key,line,snapshot}); navigate('evidence'); }}
          onEdit={editable ? key => {
            navigate('draft');
            requestAnimationFrame(() => document.getElementById('claim-input-' + key)?.focus());
          } : undefined} onVerdict={() => navigate('verdict')}/>
        {review && <ReviewTrace review={review} onInspect={inspect}/>}
      </> : <p>No graph saved for this attempt.</p>)}
      {tab === 'evidence' && legacy && <p>No versioned sources saved for this legacy result.</p>}
      {tab === 'evidence' && !legacy && <EvidenceExplorer key={id} caseId={id}
        onReview={eid => {
          navigate('draft');
          requestAnimationFrame(() => {
            const row = document.getElementById('source-' + eid) as HTMLDetailsElement | null;
            if (!row) return;
            row.open = true;
            row.scrollIntoView({block:'center'});
            row.querySelector('input')?.focus({preventScroll:true});
          });
        }} version={current.version} evidence={data.evidence || []}
        readOnly={!editable} focus={source} onBack={() => inspect(target)}
        onEvidenceUploaded={() => {setTarget(''); setSource(undefined); void refresh(); }}/>}
      {tab === 'debate' && <AdversarialDebateView proposal={legacy ? undefined : data.proposed_decision} argumentsList={snapshot?.arguments ?? []}
        crossExaminations={snapshot?.cross_examinations ?? []} review={review} onInspect={inspect}/>}
      {tab === 'whatif' && (trial?.status === 'COMPLETED' && !running ?
        <WhatIfSandbox key={trial.run_id} trial={trial} archived={archived}
          onAdopt={async () => {
            setTarget(''); setSource(undefined);
            await refresh();
            setAdopted(n => n + 1);
            setTab('draft');
          }}/> :
        <p>Complete a review or select a saved trial to explore scenarios.</p>)}
      {tab === 'verdict' && (snapshot?.review && !verdict ? <>
        <h2 className="text-xl text-amber-300">Incomplete review · no sign-off</h2>
        <ReviewTrace review={snapshot.review} onInspect={inspect}/>
      </> : <VerdictDashboard key={trial?.run_id ?? choice} caseId={id} verdict={verdict || null}
        trial={trial} canReview={!archived && !running && trial?.status === 'COMPLETED' && current.state === 'VERDICT_READY' && trial?.run_id === currentRun?.run_id}
        onEvidence={(key,id,line,snapshot) => {setTarget(key); setSource({id,line,snapshot}); navigate('evidence');}}
        onScenario={trial?.status === 'COMPLETED' && !running ? () => navigate('whatif') : undefined}
        challengeScope={scope} onChallenge={editable && confirmed && trial?.status === 'COMPLETED' ? start : undefined}
        record={trial?.record} onInspect={inspect} onReviewSubmitted={() => void refresh()}/>)}
    </div>
    <details className="rounded-xl border border-slate-800 p-4 text-sm">
      <summary className="cursor-pointer font-medium text-indigo-200">Activity history · {visibleAudit.length}</summary>
      <button className="my-3 underline" onClick={() => void refresh(choice)}>Refresh history</button>
      {moreAudit && <button className="ml-4 underline" onClick={() => void older('audit')}>Older activity</button>}
      {visibleAudit.slice().reverse().map(a => <div key={a.id} className="border-t border-slate-800 py-3">
        <p>{a.event_type.replace(/_/g,' ')} · {a.actor} · {new Date(a.timestamp + 'Z').toLocaleString()}</p>
        <p className="mt-1 break-all text-xs text-slate-400">{Object.entries(a.details).map(([k,v]) => k + ' ' + v).join(' · ')}</p>
      </div>)}
    </details>
  </div>;
}
