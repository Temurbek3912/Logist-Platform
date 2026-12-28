import { useState } from 'react';
import TopBar from './components/TopBar.jsx';
import TrackOrder from './components/TrackOrder.jsx';
import SubmitOrder from './components/SubmitOrder.jsx';
import { api } from './api.js';
import { useLanguage } from './i18n/LanguageContext.jsx';

export default function App() {
  const { t } = useLanguage();
  const [tab, setTab] = useState('track');
  // Код, с которым нужно сразу открыть вкладку «Отследить» — после успешной
  // отправки заявки (SubmitOrder::onSubmitted). null — обычное состояние.
  const [pendingTrackCode, setPendingTrackCode] = useState(null);

  function goTrack(code) {
    setPendingTrackCode(code);
    setTab('track');
  }

  return (
    <div className="app-shell">
      <TopBar />
      <nav className="tabs" role="tablist">
        <button
          type="button" role="tab" aria-selected={tab === 'track'}
          className={`tab-btn${tab === 'track' ? ' active' : ''}`}
          onClick={() => setTab('track')}
        >
          {t('app.tabTrack')}
        </button>
        <button
          type="button" role="tab" aria-selected={tab === 'submit'}
          className={`tab-btn${tab === 'submit' ? ' active' : ''}`}
          onClick={() => setTab('submit')}
        >
          {t('app.tabSubmit')}
        </button>
      </nav>
      <main className="app-main">
        {tab === 'track' && (
          <TrackOrder
            onTrack={api.trackOrder}
            initialCode={pendingTrackCode || ''}
            onInitialCodeUsed={() => setPendingTrackCode(null)}
          />
        )}
        {tab === 'submit' && <SubmitOrder onSubmit={api.createOrder} onSubmitted={goTrack} />}
      </main>
    </div>
  );
}
