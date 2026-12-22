import axios from 'axios';
import { CaseResponse, VerdictData, SensitivityData, DraftInput, GraphData } from '../types';

const API_BASE = 'http://localhost:8000/api';

export const apiClient = {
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

  async uploadDocument(caseId: string, file: File, metadata: object, preview?: {version: number; snapshot: string}) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('metadata', JSON.stringify(metadata));
    const res = await axios.post(`${API_BASE}/cases/${caseId}/upload`, formData, {
      params: preview ? {version: preview.version, snapshot: preview.snapshot} : {preview: true},
    });
    return res.data;
  },

  async startCourt(caseId: string) {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/court/start`, null, {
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

  async submitReview(caseId: string, payload: { verdict_id: string; action: string; notes: string; override_reason?: string }) {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/review`, payload);
    return res.data;
  },

  async runWhatIf(caseId: string, condition: string): Promise<{ sensitivity_analysis: SensitivityData }> {
    const res = await axios.post(`${API_BASE}/cases/${caseId}/what-if`, { condition });
    return res.data;
  },

  async getAuditLogs(caseId: string) {
    const res = await axios.get(`${API_BASE}/audit/${caseId}`);
    return res.data;
  },
};
