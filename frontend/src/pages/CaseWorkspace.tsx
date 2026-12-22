import React, { useEffect, useRef, useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import { ProviderBanner, ReviewDraft } from '../components/DraftFields';
import { ReviewTrace } from '../components/ReviewTrace';
import { ReviewState, ProviderScope, CaseResponse, VerdictData, CourtEvent, ArgumentItem, CrossExamTurnItem } from '../types';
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

export const CaseWorkspace: React.FC = () => {
  const { caseId } = useParams<{ caseId: string }>();
  const [scope, setScope] = useState<ProviderScope>();
  const [caseData, setCaseData] = useState<CaseResponse | null>(null);
  const [verdict, setVerdict] = useState<VerdictData | null>(null);
  const [events, setEvents] = useState<CourtEvent[]>([]);
  const [argumentsList, setArgumentsList] = useState<ArgumentItem[]>([]);
  const [crossExams, setCrossExams] = useState<CrossExamTurnItem[]>([]);
  const [activeTab, setActiveTab] = useState<string>('court');
  const [isRunning, setIsRunning] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);

  const [record, setRecord] = useState('');
  const [partial, setPartial] = useState<ReviewState>();
  const [notice, setNotice] = useState('');
  const revision = useRef(0);

  const clearResult = () => {
    setVerdict(null);
    setRecord('');
    setPartial(undefined);
    setArgumentsList([]);
    setCrossExams([]);
    setEvents([]);
    setNotice('');
  };

  const refresh = async () => {
    if (!caseId) return;
    const request = ++revision.current;
    try {
      const [item, health] = await Promise.all([apiClient.getCase(caseId), apiClient.getHealth()]);
      const ready = ['VERDICT_READY', 'HUMAN_REVIEW', 'CLOSED'].includes(item.state);
      const [details, result] = await Promise.all([
        apiClient.getFindings(caseId),
        ready ? apiClient.getVerdict(caseId) : null,
      ]);
      if (request !== revision.current) return;
      if (result && result.run_id !== details.run_id) throw new Error('Trial changed');
      setScope(health.provider_scope);
      setCaseData({ ...item, graph: result?.graph ?? details.graph ?? item.graph });
      setRecord(result?.report?.markdown_content ?? '');
      setPartial(details.review ?? undefined);
      setVerdict(result?.verdict ?? null);
      setArgumentsList(details.arguments ?? []);
      setCrossExams(details.cross_examinations ?? []);
      if (item.state !== 'ANALYZING') setEvents(details.events ?? []);
      setIsRunning(item.state === 'ANALYZING');
      setNotice(details.cause || result?.historical_details || '');
    } catch {
      if (request !== revision.current) return;
      clearResult();
      setIsRunning(false);
      setNotice('Could not load the current trial. Refresh to try again.');
    } finally {
      if (request === revision.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (!caseId) return;
    clearResult();
    setCaseData(null);
    setLoading(true);
    setIsRunning(false);
    void refresh();
    const socket = new WebSocket('ws://localhost:8000/api/cases/' + caseId + '/ws');
    socket.onmessage = (msg) => {
      const data: CourtEvent = JSON.parse(msg.data);
      if (data.phase === 'SUBMITTED') {
        ++revision.current;
        clearResult();
        setIsRunning(true);
      }
      setEvents((prev) => [...prev.filter(e => e.run_id === data.run_id), data]);
      if (['VERDICT_READY', 'INCOMPLETE', 'FAILED', 'CANCELLED'].includes(data.phase)) {
        void refresh();
      }
    };
    const onFocus = () => { void refresh(); };
    window.addEventListener('focus', onFocus);
    return () => {
      ++revision.current;
      window.removeEventListener('focus', onFocus);
      socket.onmessage = null;
      socket.close();
    };
  }, [caseId]);

  useEffect(() => {
    if (!isRunning) return;
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [isRunning, caseId]);

  const handleStartCourt = async () => {
    if (!caseId || isRunning) return;
    ++revision.current;
    clearResult();
    setIsRunning(true);
    try {
      await apiClient.startCourt(caseId);
      setActiveTab('verdict');
    } catch {
      setNotice('Trial could not finish. Checking saved status.');
    } finally {
      await refresh();
    }
  };

  if (!loading && !caseData) {
    return <p role="alert" className="p-8 text-amber-300">{notice || 'Case unavailable.'}</p>;
  }

  if (loading || !caseData) {
    return (
      <div className="max-w-7xl mx-auto px-4 py-24 text-center text-slate-500 font-mono">
        <div className="w-6 h-6 border-2 border-indigo-500 border-t-transparent rounded-full animate-spin mx-auto mb-3" />
        Loading Decision Case Workspace...
      </div>
    );
  }

  const confirmed = caseData.data.confirmed && scope && caseData.data.provider_scope &&
    (Object.keys(scope) as (keyof ProviderScope)[]).every(key => caseData.data.provider_scope?.[key] === scope[key]);
  const showDraft = activeTab === 'draft' || (activeTab === 'court' && !confirmed);
  const tabs = [
    { id: 'draft', label: 'Review draft', icon: FileText },
    { id: 'court', label: 'Live Court Room', icon: Gavel },
    { id: 'graph', label: 'Decision Graph', icon: Network },
    { id: 'evidence', label: 'Evidence & Documents', icon: FileText },
    { id: 'debate', label: 'Adversarial Debate', icon: Swords },
    { id: 'whatif', label: 'What-If Sandbox', icon: Sliders },
    { id: 'verdict', label: 'Verdict & Report', icon: Award },
  ];

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
      {/* Back Link & Case Header */}
      <div className="space-y-3">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-xs font-mono text-slate-400 hover:text-white transition-colors"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          Back to Portfolio
        </Link>

        <div className="flex flex-col md:flex-row items-start md:items-center justify-between gap-4 bg-slate-900/80 border border-slate-800 rounded-2xl p-6">
          <div>
            <div className="flex items-center gap-3">
              <span className="font-mono text-xs text-indigo-400 font-bold bg-indigo-500/10 px-2.5 py-0.5 rounded border border-indigo-500/20">
                {caseData.case_id}
              </span>
              <span className="text-xs font-mono px-2.5 py-0.5 rounded-full border border-slate-700 bg-slate-800 text-slate-300">
                State: {caseData.state}
              </span>
              <span className="text-xs font-mono text-slate-500">Version {caseData.version}</span>
            </div>
            <h1 className="text-2xl font-bold text-white mt-1">{caseData.title}</h1>
            <p className="text-xs text-slate-400 mt-1 max-w-3xl line-clamp-2">
              <span className="text-slate-500">Proposed Decision:</span> {caseData.proposed_decision}
            </p>
          </div>

          <div className="flex items-center gap-3">
            <div className="text-right text-xs font-mono text-slate-400 hidden sm:block">
              <div>{caseData.data?.claims?.length || 0} Claims Extracted</div>
              <div className="text-slate-500">{caseData.data?.evidence?.length || 0} Evidence Items</div>
            </div>
          </div>
        </div>
      </div>

      {scope && !showDraft && <ProviderBanner scope={caseData.data.confirmed && verdict ? caseData.data.provider_scope || scope : scope}/>}
      {!!caseData.data.exclusions?.length && <p className="text-sm text-amber-300">
        Excluded material cannot support this decision. {caseData.data.exclusions.join(' · ')}
      </p>}
      {notice && <p role="status" className="text-sm text-amber-300">{notice}</p>}

      {/* Navigation Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-800 overflow-x-auto pb-px">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`flex items-center gap-2 px-4 py-3 text-xs font-mono font-medium border-b-2 transition-all whitespace-nowrap ${
                isActive
                  ? 'border-indigo-500 text-indigo-400 bg-indigo-500/5'
                  : 'border-transparent text-slate-400 hover:text-slate-200 hover:border-slate-700'
              }`}
            >
              <Icon className="w-4 h-4" />
              {tab.label}
              {tab.id === 'verdict' && verdict && (
                <span className="w-2 h-2 rounded-full bg-emerald-400" />
              )}
            </button>
          );
        })}
      </div>

      {/* Tab Content */}
      <div className="mt-6">
        {scope && !isRunning && (
          <div hidden={!showDraft}>
            <ReviewDraft key={caseData.case_id + String(caseData.data.confirmed) + JSON.stringify(scope)}
              item={caseData} scope={scope}
              onConfirmed={() => { clearResult(); setActiveTab('court'); void refresh(); }}/>
          </div>
        )}
        {activeTab === 'draft' && isRunning && <p>Editing is paused during a trial.</p>}
        {activeTab === 'court' && (confirmed || isRunning) && (
          <LiveCourtRoom
            caseId={caseId!}
            state={isRunning ? 'ANALYZING' : caseData.state}
            events={events}
            onStartCourt={handleStartCourt}
            isRunning={isRunning}
          />
        )}

        {activeTab === 'graph' && <div className="space-y-4">
          {(verdict?.review || partial) && <ReviewTrace review={(verdict?.review || partial)!}/>}
          <DecisionGraphViewer key={verdict?.verdict_id || caseData.state} graph={caseData.graph} />
        </div>}

        {activeTab === 'evidence' && (
          <EvidenceExplorer
            caseId={caseId!}
            evidence={caseData.data?.evidence || []}
            onEvidenceUploaded={() => {
              clearResult();
              void refresh();
            }}
          />
        )}

        {activeTab === 'debate' && (
          <AdversarialDebateView
            argumentsList={argumentsList}
            crossExaminations={crossExams}
          />
        )}

        {activeTab === 'whatif' && <WhatIfSandbox caseId={caseId!} />}

        {activeTab === 'verdict' && partial && <div className="space-y-4">
          <h2 className="text-xl text-amber-300">Incomplete review · no sign-off</h2>
          <ReviewTrace review={partial}/>
        </div>}
        {activeTab === 'verdict' && !partial && (
          <VerdictDashboard
            caseId={caseId!}
            verdict={verdict}
            record={record}
            key={verdict?.verdict_id}
            onReviewSubmitted={refresh}
          />
        )}
      </div>
    </div>
  );
};
