import React, { useEffect, useState } from 'react';

// In the desktop app (python -m backend.desktop) on Windows, the page draws the window's
// title bar: the top bar drags the window, and these are its minimize, maximize and close
// buttons. In a browser there is no pywebview and nothing is drawn.

const api = () => window.pywebview?.api;

// Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10), as system buttons use
const GLYPH = { minimize: '\uE921', maximize: '\uE922', restore: '\uE923', close: '\uE8BB' };

export function useDesktopWindow() {
  // null until the desktop app says it draws its own title bar
  const [state, setState] = useState(null);

  useEffect(() => {
    let alive = true;
    const load = () => {
      api()?.window_state?.().then((s) => {
        if (alive && s?.custom_title_bar) setState({ maximized: Boolean(s.maximized) });
      });
    };
    const onChange = (e) => setState((s) => s && { maximized: Boolean(e.detail?.maximized) });

    if (api()?.window_state) load();
    window.addEventListener('pywebviewready', load);
    window.addEventListener('satyank-window', onChange);
    return () => {
      alive = false;
      window.removeEventListener('pywebviewready', load);
      window.removeEventListener('satyank-window', onChange);
    };
  }, []);

  return state;
}

export default function WindowControls({ maximized }) {
  // The app-region classes let Windows treat these as the real system buttons (Snap Layouts
  // on maximize). Where it does, the click never reaches the page; where it doesn't,
  // onClick does the same thing.
  return (
    <div className="window-controls">
      <button type="button" className="window-btn minimize" aria-label="Minimize" title="Minimize"
        onClick={() => api()?.minimize()}>
        <span aria-hidden="true">{GLYPH.minimize}</span>
      </button>
      <button type="button" className="window-btn maximize" aria-label={maximized ? 'Restore' : 'Maximize'}
        title={maximized ? 'Restore' : 'Maximize'} onClick={() => api()?.toggle_maximize()}>
        <span aria-hidden="true">{maximized ? GLYPH.restore : GLYPH.maximize}</span>
      </button>
      <button type="button" className="window-btn close" aria-label="Close" title="Close"
        onClick={() => api()?.close()}>
        <span aria-hidden="true">{GLYPH.close}</span>
      </button>
    </div>
  );
}
