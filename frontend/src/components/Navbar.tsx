import React, {useEffect, useState} from 'react';
import {apiClient} from '../api/client';
import { Link, useLocation } from 'react-router-dom';
import { Scale, PlusCircle, LayoutDashboard, Shield, Activity } from 'lucide-react';

export const Navbar: React.FC = () => {
  const location = useLocation();
  const [status, setStatus] = useState('Checking service');
  useEffect(() => {
    let alive = true;
    const check = () => apiClient.getHealth().then(h => {
      if (alive) setStatus(h.status === 'healthy' ? h.provider_scope.mode + ' · ' + h.provider_scope.model : 'Service unavailable');
    }).catch(() => { if (alive) setStatus('Service unavailable'); });
    void check();
    const timer = window.setInterval(check, 30000);
    window.addEventListener('online', check);
    return () => { alive = false; window.clearInterval(timer); window.removeEventListener('online', check); };
  }, [location.pathname]);

  const navItems = [
    { label: 'Dashboard', path: '/', icon: LayoutDashboard },
    { label: 'New Decision Case', path: '/create', icon: PlusCircle },
  ];

  return (
    <header className="border-b border-slate-800 bg-slate-950/80 backdrop-blur lg:sticky top-0 z-50">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 min-h-16 flex flex-wrap items-center justify-between gap-2 py-2">
        <Link to="/" className="flex items-center gap-3 group">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-indigo-500 to-purple-600 flex items-center justify-center shadow-lg shadow-indigo-500/20 group-hover:scale-105 transition-transform">
            <Scale className="w-6 h-6 text-white" />
          </div>
          <div>
            <div className="font-bold text-lg text-white flex items-center gap-2">
              Multi-Agent Decision Court
              <span className="text-[10px] font-mono uppercase bg-indigo-500/20 text-indigo-400 px-2 py-0.5 rounded-full border border-indigo-500/30">
                MADC
              </span>
            </div>
            <p className="text-xs text-slate-400">Independent technical decision review</p>
          </div>
        </Link>

        <nav className="flex flex-wrap items-center gap-2">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = location.pathname === item.path;
            return (
              <Link
                key={item.path}
                to={item.path}
                className={`flex items-center gap-2 px-3.5 py-2 rounded-lg text-sm font-medium transition-colors ${
                  isActive
                    ? 'bg-indigo-600/20 text-indigo-400 border border-indigo-500/30'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900'
                }`}
              >
                <Icon className="w-4 h-4" />
                {item.label}
              </Link>
            );
          })}

          <div className="hidden h-4 w-px bg-slate-800 mx-2 lg:block" />

          <div role="status" className="flex items-center gap-2 rounded-full border border-slate-700 px-3 py-1.5 text-xs text-slate-300">
            <Activity className="w-3.5 h-3.5" />
            Setup · {status}
          </div>
        </nav>
      </div>
    </header>
  );
};
