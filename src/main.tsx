import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { ErrorBoundary } from './components/ErrorBoundary';
import App from './App';
import './index.css';

function fallback() {
  const root = document.getElementById('root');
  if (!root || root.dataset.fallback === '1') return;
  root.dataset.fallback = '1';
  const section = document.createElement('section');
  section.className = 'boot-error';
  const heading = document.createElement('h1');
  heading.textContent = 'SmartPip could not start';
  const detail = document.createElement('p');
  detail.textContent = 'Reload the application. Execution is unavailable.';
  const reload = document.createElement('button');
  reload.className = 'primary-button';
  reload.textContent = 'Reload';
  reload.addEventListener('click', () => window.location.reload());
  section.append(heading, detail, reload);
  root.replaceChildren(section);
}
window.addEventListener('error', () => { console.error('SmartPip runtime error'); fallback(); });
window.addEventListener('unhandledrejection', () => { console.error('SmartPip request failed'); });
const root = document.getElementById('root');
if (root) {
  try { createRoot(root).render(<StrictMode><ErrorBoundary><App/></ErrorBoundary></StrictMode>); }
  catch { fallback(); }
}
