import http from 'axios';
import { ObservationPreview, CaseResponse, VerdictData, ScenarioChange, ScenarioList, Scenario, DraftInput, GraphData, Portfolio, RunSummary, Trial, AuditEntry } from '../types';

const env = (import.meta as ImportMeta & {env?: Record<string, string>}).env;
export const secureOrigin = typeof window !== 'undefined' && window.location.protocol === 'https:';
const origin = secureOrigin ? window.location.origin : (env?.VITE_API_ORIGIN || 'http://localhost:8000').replace(/\/$/, '');
const API_BASE = origin + '/api';
const wsOrigin = secureOrigin ? origin.replace(/^https/, 'wss') :
  (env?.VITE_WS_ORIGIN || origin.replace(/^http/, 'ws')).replace(/\/$/, '');
export type Profile = {authenticated:boolean; user_id:string; organization_id:string; role:'ANALYST'|'REVIEWER';
  context:string; remaining_seconds:number};
export type EvidenceView = {
  rationale:string;
  checks: {label:string; status:string; hard:boolean; readings: {
    option:string; line:number; quote:string; evidence_id:string; result:string;
    conditions:Record<string,string|null>}[]; context:{quote:string; line:number; evidence_id:string}[]; gaps:string[]}[];
  unknowns:string[]; objection:string; next_check:string; selected?:string;
  comparison:{option:string; unmet:string[]}[];
};
export type ReviewItem = {case_id:string; run_id:string; verdict_id:string; version:number; title:string;
  problem:string; proposal:string; recommendation:string; rationale:string; evidence?:EvidenceView};
const axios = http.create();
if (secureOrigin) {
  axios.interceptors.response.use(response => response, error => {
    if (error.response?.status === 401) window.dispatchEvent(new Event('court-expired'));
    return Promise.reject(error);
  });
}
const trialPath = (id: string, run: string) => API_BASE + '/cases/' + id + '/runs/' + run;

export const apiClient = {
  async observations(caseId:string, version:number, body:object): Promise<ObservationPreview> {
    return (await axios.post(API_BASE + '/cases/' + caseId + '/observations', body, {params:{version}})).data;
  },
  async previewTarget(draft: DraftInput): Promise<{limit:string; claim:boolean; hard:boolean}> {
    return (await axios.post(API_BASE + '/cases/preview/target', draft)).data;
  },
  async profile(): Promise<Profile> {
    const profile = (await axios.get<Profile>(API_BASE + '/auth/me')).data;
    if (profile.authenticated) axios.defaults.headers.common['X-Court-Context'] = profile.context;
    return profile;
  },
  async login(user_id:string, access_key:string) {
    if (!secureOrigin) throw new Error('HTTPS required');
    await axios.post(API_BASE + '/auth/login', {user_id, access_key});
  },
  async logout() { await axios.post(API_BASE + '/auth/logout'); },
  async previewEvidence(id:string, run:string): Promise<EvidenceView | null> {
    return (await axios.get(trialPath(id,run) + '/review-preview')).data;
  },
  async assign(id:string, run:string, reviewer_id:string | null, share_evidence=false) {
    await axios.post(trialPath(id,run) + '/reviewer', {reviewer_id, share_evidence});
  },
  async pending(): Promise<ReviewItem[]> {
    return (await axios.get(API_BASE + '/cases/reviews/pending')).data;
  },
  async portfolio(offset: number, limit: number): Promise<Portfolio> {
    return (await axios.get(API_BASE + '/cases', {params: {summary: true, offset, limit}})).data;
  },
  async history(id: string, offset = 0): Promise<{has_more: boolean; version: number; state: string; latest_completed_run_id?: string; runs: RunSummary[]; legacy_verdicts: {verdict_id: string; verdict: VerdictData; version: number}[]}> {
    return (await axios.get(API_BASE + '/cases/' + id + '/runs', {params:{limit:20, offset}})).data;
  },
  async trial(id: string, run: string): Promise<Trial> {
    return (await axios.get(trialPath(id, run), {params:{compact:true}})).data;
  },
  events(id: string, run: string, after: number) {
    return new WebSocket(wsOrigin + '/api/cases/' + id + '/ws?' + new URLSearchParams({run_id: run, after: String(after)}));
  },
  async download(id: string, run: string, version: number) {
    const response = await axios.get(trialPath(id, run) + '/record', {responseType: 'blob'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(response.data);
    link.download = 'ADR-v' + version + '-' + run + '.md';
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  },
  async getHealth() {
    const res = await axios.get(`${API_BASE}/health`);
    return res.data;
  },

  async listCases(): Promise<CaseResponse[]> {
    const res = await axios.get(`${API_BASE}/cases`);
    return res.data;
  },

  async getCase(caseId: string): Promise<CaseResponse> {
    const res = await axios.get(`${API_BASE}/cases/${caseId}`);
    return res.data;
  },

  async createCase(payload: DraftInput): Promise<CaseResponse> {
    const res = await axios.post(`${API_BASE}/cases`, payload);
    return res.data;
  },

  async confirm(caseId: string, payload: object) {
    return (await axios.post(API_BASE + '/cases/' + caseId + '/confirm', payload)).data;
  },

  async uploadDocument(caseId: string, file: File, metadata: object, preview?: {version: number; snapshot: string}, replace_id?: string, version?: number) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('metadata', JSON.stringify(metadata));
    const res = await axios.post(`${API_BASE}/cases/${caseId}/upload`, formData, {
      params: preview ? {version: preview.version, snapshot: preview.snapshot, replace_id} : {preview: true, replace_id, version},
    });
    return res.data;
  },

  async startCourt(caseId: string, full = false, challenge_version?: number) {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/court/start`, null, {
        params: {full, challenge_version},
      headers: { 'Idempotency-Key': crypto.randomUUID() },
    });
    return res.data;
  },

  async getFindings(caseId: string) {
    const res = await axios.get(`${API_BASE}/cases/${caseId}/findings`);
    return res.data;
  },

  async getVerdict(caseId: string): Promise<{ verdict: VerdictData; graph?: GraphData; report?: {markdown_content: string}; run_id: string | null; historical_details?: string }> {
    const res = await axios.get(`${API_BASE}/cases/${caseId}/verdict`);
    return res.data;
  },

  async submitReview(caseId: string, payload: { run_id: string; version: number; verdict_id: string; action: string; notes: string; override_reason?: string }) {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/review`, payload);
    return res.data;
  },

  async scenarios(id: string, run: string): Promise<ScenarioList> {
    return (await axios.get(trialPath(id, run) + '/scenarios')).data;
  },
  async scenario(id: string, run: string, scenario: string): Promise<Scenario> {
    return (await axios.get(trialPath(id, run) + '/scenarios/' + scenario)).data;
  },
  async runWhatIf(id: string, change: ScenarioChange & {confirmed: boolean; allow_live: boolean}): Promise<Scenario> {
    return (await axios.post(API_BASE + '/cases/' + id + '/what-if', change)).data;
  },
  async adopt(id: string, run: string, scenario: string) {
    await axios.post(trialPath(id, run) + '/scenarios/' + scenario + '/adopt');
  },

  async getAuditLogs(caseId: string, before?: number): Promise<AuditEntry[]> {
    const res = await axios.get(`${API_BASE}/audit/${caseId}`, {params:{limit:50, before}});
    return res.data;
  },
};
