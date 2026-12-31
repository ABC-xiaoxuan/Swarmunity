(() => {
  if (!window.isSecureContext || !('serviceWorker' in navigator)) return;
  const base = new URL('./', document.currentScript.src);
  navigator.serviceWorker.register(new URL('sw.js', base), {
    scope: base.href, updateViaCache: 'none'
  }).catch(error => console.warn('Swarmunity: offline mode unavailable', error));
})();
