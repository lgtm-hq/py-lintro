import '../styles/code-view.css';

const preferenceKey = 'lintro-code-view';

/** Read saved plain-code preference from localStorage. */
export function savedCodeView() {
  try {
    return localStorage.getItem(preferenceKey) === 'plain' ? 'plain' : 'syntax';
  } catch {
    return 'syntax';
  }
}

let currentView = savedCodeView();

function syncDocumentCodeView() {
  document.documentElement.dataset.codeView = currentView;
  document.querySelectorAll('button[data-code-view-toggle]').forEach((control) => {
    control.setAttribute('aria-pressed', String(currentView === 'plain'));
  });
}

/**
 * Bind a single quiet global Plain code toggle button (e.g. inside the display menu).
 * Applies across prose code blocks and interactive showcase panels via html[data-code-view].
 * @param {HTMLButtonElement} button
 */
export function bindGlobalCodeViewToggle(button) {
  // currentView was read from storage once, at module load. Rebinding must not reread
  // it: when storage writes fail, the in-memory choice is the only record of it.
  syncDocumentCodeView();
  if (button.dataset.codeViewBound === 'true') return;
  button.dataset.codeViewBound = 'true';
  button.addEventListener('click', () => {
    currentView = currentView === 'plain' ? 'syntax' : 'plain';
    syncDocumentCodeView();
    try {
      localStorage.setItem(preferenceKey, currentView);
    } catch {
      button.title = 'Code view changed for this page; your browser could not save the preference';
    }
  });
}
