'use client';

import React from 'react';
import dynamic from 'next/dynamic';

const loading = () => (
  <div className="h-full w-full flex items-center justify-center text-terminal-amber/30 font-mono text-[10px]">
    LOADING...
  </div>
);

const MoversWidget = dynamic(() => import('./widgets/MoversWidget').then((m) => m.MoversWidget), { ssr: false, loading });
const PosWidget = dynamic(() => import('./widgets/PosWidget').then((m) => m.PosWidget), { ssr: false, loading });
const OrderWidget = dynamic(() => import('./widgets/OrderWidget').then((m) => m.OrderWidget), { ssr: false, loading });
const CompanyWidget = dynamic(() => import('./widgets/CompanyWidget').then((m) => m.CompanyWidget), { ssr: false, loading });
const ChartWidget = dynamic(() => import('./widgets/ChartWidget').then((m) => m.ChartWidget), { ssr: false, loading });
const WatchWidget = dynamic(() => import('./widgets/WatchWidget').then((m) => m.WatchWidget), { ssr: false, loading });
const LargedealsWidget = dynamic(() => import('./widgets/LargedealsWidget').then((m) => m.LargedealsWidget), { ssr: false, loading });
const BreakoutsWidget = dynamic(() => import('./widgets/BreakoutsWidget').then((m) => m.BreakoutsWidget), { ssr: false, loading });
const NewsWidget = dynamic(() => import('./widgets/NewsWidget').then((m) => m.NewsWidget), { ssr: false, loading });
const AnalysisWidget = dynamic(() => import('./widgets/AnalysisWidget').then((m) => m.AnalysisWidget), { ssr: false, loading });
const NotifWidget = dynamic(() => import('./widgets/NotifWidget').then((m) => m.NotifWidget), { ssr: false, loading });
const ScreenerWidget = dynamic(() => import('./widgets/ScreenerWidget').then((m) => m.ScreenerWidget), { ssr: false, loading });
const AnnouncementsWidget = dynamic(() => import('./widgets/AnnouncementsWidget').then((m) => m.AnnouncementsWidget), { ssr: false, loading });
const DocsWidget = dynamic(() => import('./widgets/DocsWidget').then((m) => m.DocsWidget), { ssr: false, loading });
const AiWidget = dynamic(() => import('./widgets/AiWidget').then((m) => m.AiWidget), { ssr: false, loading });
const PortfolioWidget = dynamic(() => import('./widgets/PortfolioWidget').then((m) => m.PortfolioWidget), { ssr: false, loading });
const AdminWidget = dynamic(() => import('./widgets/AdminWidget').then((m) => m.AdminWidget), { ssr: false, loading });
const AiPicksWidget = dynamic(() => import('./widgets/AiPicksWidget').then((m) => m.AiPicksWidget), { ssr: false, loading });

interface WidgetRendererProps {
  title: string;
  panelId: string;
  symbolOverride?: string;
}

export function WidgetRenderer({ title, panelId, symbolOverride }: WidgetRendererProps) {
  switch (title) {
    case 'TOP':      return <MoversWidget />;
    case 'POS':      return <PosWidget />;
    case 'ORDER':    return <OrderWidget panelId={panelId} />;
    case 'COMPANY':  return <CompanyWidget panelId={panelId} symbolOverride={symbolOverride} />;
    case 'CHART':    return <ChartWidget panelId={panelId} symbolOverride={symbolOverride} />;
    case 'WATCH':    return <WatchWidget />;
    case 'LARGEDEALS': return <LargedealsWidget />;
    case 'BREAKOUTS': return <BreakoutsWidget />;
    case 'NEWS':     return <NewsWidget />;
    case 'ANALYSIS': return <AnalysisWidget />;
    case 'NOTIF':   return <NotifWidget />;
    case 'ANNC':     return <AnnouncementsWidget />;
    case 'SCAN':     return <NotifWidget defaultWatchlist="all" />;
    case 'SCREENER': return <ScreenerWidget />;
    case 'DOCS':     return <DocsWidget />;
    case 'AI':       return <AiWidget />;
    case 'PORTFOLIO': return <PortfolioWidget />;
    case 'ADMIN':    return <AdminWidget />;
    case 'PICKS':    return <AiPicksWidget panelId={panelId} />;
    default:
      return (
        <div className="text-terminal-amber/50 text-xs font-mono h-full w-full flex items-center justify-center">
          [{title} WIDGET NOT FOUND]
        </div>
      );
  }
}
