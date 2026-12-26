import React, {useEffect, useState} from 'react';
import {apiClient, Profile, ReviewItem, EvidenceView, secureOrigin} from '../api/client';

const input = 'block w-full p-2 mt-1 rounded border border-slate-600 bg-slate-950';
const button = 'bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 px-4 py-2 rounded';
const panel = 'mx-auto max-w-2xl space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-6';

export function Access({children}: {children: React.ReactNode}) {
  const [profile, setProfile] = useState<Profile>();
  const [message, setMessage] = useState('');
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!secureOrigin) return;
    let active = true;
    let expiry: number;
    let locked = false;
    const lock = () => {
      if (!active) return;
      locked = true;
      setProfile(undefined);
      setReady(true);
      setMessage('');
    };
    const check = async () => {
      if (locked) return;
      try {
        const next = await apiClient.profile();
        if (!active || locked) return;
        if (!next.authenticated) return lock();
        setProfile(next);
        window.clearTimeout(expiry);
        expiry = window.setTimeout(lock, next.remaining_seconds * 1000);
      } catch { lock(); }
    };
    void check();
    const timer = window.setInterval(check, 15000);
    window.addEventListener('court-expired', lock);
    window.addEventListener('pageshow', check);
    return () => {
      active = false;
      window.clearTimeout(expiry);
      window.clearInterval(timer);
      window.removeEventListener('court-expired', lock);
      window.removeEventListener('pageshow', check);
    };
  }, []);
  if (!secureOrigin) return <>{children}</>;
  if (!profile) return <main className="min-h-screen bg-slate-950 text-white py-20 px-4">
    {ready ? <form className={panel} onSubmit={async e => {
      e.preventDefault();
      const form = new FormData(e.currentTarget);
      e.currentTarget.reset();
      try {
        await apiClient.login(String(form.get('user')), String(form.get('key')));
        window.location.replace('/');
      } catch { setMessage('Sign-in failed. Check your access or try again later.'); }
    }}>
      <h1 className="text-2xl font-bold">Sign in to Decision Court</h1>
      <p>Use your operator-issued credentials. Reviews use simulated model responses.</p>
      <label className="block">User ID<input className={input} name="user" autoComplete="username" required/></label>
      <label className="block">Access key<input className={input} name="key" type="password" autoComplete="current-password" required/></label>
      <button className={button}>Sign in</button>
      <p role="status">{message}</p>
    </form> : <p>Checking access…</p>}
  </main>;
  return <div key={profile.context} className="min-h-screen bg-slate-950 text-slate-100">
    <div className="flex flex-wrap items-center justify-center gap-4 p-3 text-sm">
      <span>{profile.organization_id} · {profile.user_id} · {profile.role}</span>
      <button className={button} onClick={async () => {
        try { await apiClient.logout(); window.location.replace('/'); }
        catch { setMessage('Sign-out could not be confirmed. Close this browser.'); }
      }}>Sign out</button>
      {message && <span role="alert">{message}</span>}
    </div>
    {profile.role === 'REVIEWER' ? <Inbox/> : children}
  </div>;
}

function ReviewEvidence({evidence}: {evidence: EvidenceView}) {
  return <section className="space-y-3 break-words rounded-lg bg-slate-950 p-4 text-sm">
    <strong>Deciding evidence</strong><p>{evidence.rationale}</p>
    {evidence.checks.map((check,i) => <article className="space-y-1 border-t border-slate-700 pt-3" key={i}>
      <h4>{check.hard && 'Required · '}{check.label} · {check.status}</h4>
      {check.readings.map((ref,j) => <div key={j} className="pl-2">
        <p>{ref.option} · {ref.result} · {ref.quote}</p>
        <p className="text-xs text-slate-400">{ref.evidence_id} · line {ref.line} · {Object.values(ref.conditions).filter(Boolean).join(' · ')}</p>
      </div>)}
      {check.context.map((note,j) => <p key={j}>{note.evidence_id} · line {note.line} · {note.quote}</p>)}
      {check.gaps.map((gap,j) => <p key={j} className="text-amber-200">{gap}</p>)}
    </article>)}
    {evidence.comparison.map(item => <p key={item.option}>{item.option} · {item.unmet.join(', ') || 'All checked targets met'}</p>)}
    <p>{evidence.objection}</p>
    {evidence.unknowns.map((gap,i) => <p key={i}>{gap}</p>)}
    <p>Next test · {evidence.next_check}</p>
  </section>;
}

export function Assignment({id, run}: {id: string; run: string}) {
  const [name, setName] = useState('');
  const [status, setStatus] = useState('');
  const [preview, setPreview] = useState<EvidenceView | null>();
  const [share, setShare] = useState(false);
  const assign = async (user: string | null) => {
    try {
      await apiClient.assign(id, run, user, !!user && !!preview && share);
      setShare(false);
      setStatus(user ? 'Assigned to ' + user : 'Access removed.');
    } catch { setStatus('Check the reviewer ID and refresh the current run.'); }
  };
  return <div className="space-y-3">
    <p>Share the title, problem, proposal and recommendation with one reviewer. Summary access permits acknowledgement or a revision request. A new assignment replaces the previous one.</p>
    <button className="text-indigo-200 underline" onClick={async () => {
      try {setPreview(await apiClient.previewEvidence(id,run));} catch {setStatus('Refresh before sharing.');}
    }}>Preview evidence for this run</button>
    {preview === null && <p>Rerun the review to share verified evidence.</p>}
    {preview && <><ReviewEvidence evidence={preview}/>
      <label className="block"><input type="checkbox" checked={share} onChange={e => setShare(e.target.checked)}/>
        {' '}Share this evidence and rationale for this run only</label></>}
    <label className="block">Reviewer ID<input className={input} value={name} onChange={e => {setName(e.target.value); setShare(false);}}/></label>
    <div className="flex flex-wrap gap-2">
      <button className={button} disabled={!name.trim()} onClick={() => assign(name.trim())}>Assign reviewer</button>
      <button className={button} onClick={() => assign(null)}>Remove access</button>
    </div>
    <p role="status">{status}</p>
  </div>;
}

function Inbox() {
  const [rows, setRows] = useState<ReviewItem[]>();
  const [message, setMessage] = useState('');
  useEffect(() => {
    let active = true;
    const refresh = () => apiClient.pending().then(items => {
      if (active) setRows(items);
    }).catch(() => { if (active) setRows(undefined); });
    void refresh();
    const timer = window.setInterval(refresh, 10000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);
  return <main className="p-4 space-y-5">
    <h1 className="text-center text-2xl font-bold">Assigned recommendations</h1>
    <p className="text-center">Simulated analysis · Request a revision if the summary lacks enough evidence.</p>
    <p role="status" className="text-center">{message}</p>
    {!rows ? <p className="text-center">Checking assignments…</p> : !rows.length && <p className="text-center">No pending reviews.</p>}
    {rows?.map(item => <form className={panel} key={item.run_id} onSubmit={async e => {
      e.preventDefault();
      const form = new FormData(e.currentTarget);
      const action = String(form.get('action'));
      const notes = String(form.get('notes')).trim();
      const reason = String(form.get('reason')).trim();
      if (!notes || (action !== 'ACCEPT' && action !== 'ACKNOWLEDGE' && !reason)) return setMessage('Add notes and explain any change or rejection.');
      try {
        const result = await apiClient.submitReview(item.case_id, {run_id:item.run_id, version:item.version,
          verdict_id:item.verdict_id, action, notes, override_reason: reason || undefined});
        setRows(list => list?.filter(row => row.run_id !== item.run_id));
        setMessage(result.meaning);
      } catch { setMessage('Decision could not be saved. Check the current assignment.'); }
    }}>
      <h2 className="text-lg font-bold break-words">{item.title} · v{item.version}</h2>
      <p>{item.problem}</p><p>Proposal · {item.proposal}</p>
      <strong>{item.recommendation}</strong>{!item.evidence && <p>{item.rationale}</p>}
      {item.evidence && <ReviewEvidence evidence={item.evidence}/>}
      <label className="block">Decision<select className={input} name="action" required defaultValue="">
        <option value="" disabled>Choose a decision</option>
        <option value="ACKNOWLEDGE">Acknowledge only</option>
        {item.evidence && <option value="ACCEPT">Accept recommendation</option>}<option value="MODIFY">Request revision</option>
        <option value="REJECT">Reject</option>
      </select></label>
      <label className="block">Review notes (required)<textarea className={input} name="notes" maxLength={4000} required/></label>
      <label className="block">Override reason (required for revision or rejection)<textarea className={input} name="reason" maxLength={4000}/></label>
      <button className={button}>Record decision</button>
    </form>)}
  </main>;
}
