import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import './main.scss';
import { App } from './App';
import { prefetchViews } from './routes';
import { applyTheme, readStoredChoice, resolveTheme, systemPrefersDark } from './theme/theme';

// Apply the stored theme before the first render, so a Light user never sees a Dark frame.
applyTheme(resolveTheme(readStoredChoice(), systemPrefersDark()));

const container = document.getElementById('root');
if (!container) throw new Error('KubePulse: #root element missing from index.html');

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

/** After the first page has its data; Safari has no requestIdleCallback. */
const PREFETCH_AFTER_MS = 1_500;
window.addEventListener('load', () => {
  window.setTimeout(() => void prefetchViews(), PREFETCH_AFTER_MS);
});
