import axios from 'axios';
import { CaseResponse, VerdictData, ScenarioChange, ScenarioList, Scenario, DraftInput, GraphData, Portfolio, RunSummary, Trial, AuditEntry } from '../types';

const env = (import.meta as ImportMeta & {env?: Record<string, string>}).env;
const origin = (env?.VITE_API_ORIGIN || 'http://localhost:8000').replace(/\/$/, '');
const API_BASE = origin + '/api';
const wsOrigin = (env?.VITE_WS_ORIGIN || origin.replace(/^http/, 'ws')).replace(/\/$/, '');
const trialPath = (id: string, run: string) => API_BASE + '/cases/' + id + '/runs/' + run;

export const apiClient = {
  async portfolio(offset: number, limit: number): Promise<Portfolio> {
    return (await axios.get(API_BASE + '/cases', {params: {summary: true, offset, limit}})).data;
  },
  async history(id: string): Promise<{version: number; state: string; latest_completed_run_id?: string; runs: RunSummary[]; legacy_verdicts: {verdict_id: string; verdict: VerdictData; version: number}[]}> {
    return (await axios.get(API_BASE + '/cases/' + id + '/runs')).data;
  },
  async trial(id: string, run: string): Promise<Trial> {
    return (await axios.get(trialPath(id, run))).data;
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

  async startCourt(caseId: string, full = false) {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/court/start`, null, {
        params: {full},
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

  async getAuditLogs(caseId: string): Promise<AuditEntry[]> {
    const res = await axios.get(`${API_BASE}/audit/${caseId}`);
    return res.data;
  },
};
