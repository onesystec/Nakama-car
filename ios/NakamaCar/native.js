(function () {
  if (window.__nakamaNativeInstalled || location.origin !== 'https://nakama-car-web-production.up.railway.app') return;
  window.__nakamaNativeInstalled = true;
  // The page checks this flag to know the camera works through <input capture>.
  window.__nakamaCamera = true;
  var bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.nakamaPdf;
  window.__nakamaReadBlob = function (url) {
    if (!bridge || !String(url).startsWith('blob:' + location.origin + '/')) return;
    if (window.__nakamaPdfBusy) return;
    window.__nakamaPdfBusy = true;
    fetch(url).then(function (response) { return response.blob(); }).then(function (blob) {
      if (blob.size > 16 * 1024 * 1024) throw new Error('too large');
      var reader = new FileReader();
      reader.onload = function () {
        window.__nakamaPdfBusy = false;
        bridge.postMessage({ data: String(reader.result).split(',')[1], type: blob.type || 'application/pdf' });
      };
      reader.onerror = function () { window.__nakamaPdfBusy = false; alert('PDF non disponibile / PDF no disponible'); };
      reader.readAsDataURL(blob);
    }).catch(function () { window.__nakamaPdfBusy = false; alert('PDF non disponibile / PDF no disponible'); });
  };
  // Pop-ups: blob documents go to the share sheet, other https/mail/phone links to the system.
  window.open = function (url) {
    if (typeof url !== 'string' || url === '') return null;
    if (url.startsWith('blob:' + location.origin + '/')) window.__nakamaReadBlob(url);
    else {
      try {
        var target = new URL(url, location.href);
        if (['https:', 'mailto:', 'tel:'].includes(target.protocol)) location.href = target.href;
      } catch (_) {}
    }
    return null;
  };
})();
