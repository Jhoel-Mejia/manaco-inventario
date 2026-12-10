function showPendingSubmission(form, submitter) {
  if (!submitter) return;
  if (submitter.name) {
    let mirror = form.querySelector('[data-submitter-mirror="1"]');
    if (!mirror) {
      mirror = document.createElement('input');
      mirror.type = 'hidden';
      mirror.dataset.submitterMirror = '1';
      form.append(mirror);
    }
    mirror.name = submitter.name;
    mirror.value = submitter.value;
  }
  submitter.disabled = true;
  submitter.textContent = submitter.name === 'confirm' ? 'Registrando…' : 'Preparando revisión…';
}
document.addEventListener('DOMContentLoaded', () => {
  const temporaryPassword = document.querySelector('#temporary-password');
  if (temporaryPassword) window.addEventListener('pagehide', () => {
    temporaryPassword.removeAttribute('value');
    temporaryPassword.value = '';
  });
  const kind = document.querySelector('#id_kind'), cost = document.querySelector('#cost-field');
  if (kind && cost) {
    const update = () => {
      cost.hidden = kind.value !== 'ENTRADA';
      const input = cost.querySelector('input');
      if (input) input.required = kind.value === 'ENTRADA';
    };
    kind.addEventListener('change', update);
    update();
  }
  const error = document.querySelector('#form-error') || document.querySelector('[aria-invalid="true"]');
  if (error) error.focus();
  function closeProfilesOutside(event) {
    for (const profile of document.querySelectorAll('.profile-menu[open]')) {
      if (!profile.contains(event.target)) profile.open = false;
    }
  }
  document.addEventListener('pointerdown', closeProfilesOutside);
  document.addEventListener('focusin', closeProfilesOutside);
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const profile = document.activeElement?.closest('.profile-menu[open]');
    if (!profile) return;
    event.preventDefault();
    profile.open = false;
    profile.querySelector('summary').focus();
  });
  let isOnline = navigator.onLine !== false, inFlightProbe = null, isDirty = false;
  const alert = document.querySelector('#connectivity-alert');
  const guarded = form => form.matches('[data-dirty-guard], #movement-form');
  function setConnectivityState(online) {
    isOnline = online;
    document.querySelector('#sync-status-bar')?.classList.toggle('is-offline', !online);
    const label = document.querySelector('#sync-status-label');
    if (label) label.textContent = online ? 'En línea' : 'Sin conexión';
    if (alert) alert.hidden = online;
  }
  function blocked() { setConnectivityState(false); alert?.focus(); }
  function probeHealth() {
    if (inFlightProbe) return inFlightProbe;
    inFlightProbe = (async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 3000);
      try {
        const response = await fetch('/salud/', {method:'GET', cache:'no-store', credentials:'same-origin', signal:controller.signal});
        if (response.status === 200) { setConnectivityState(true); return true; }
        if (response.status >= 500) setConnectivityState(false);
        return false;
      } catch (_) { setConnectivityState(false); return false; }
      finally { clearTimeout(timer); inFlightProbe = null; }
    })();
    return inFlightProbe;
  }
  for (const name of ['input','change']) document.querySelector('#main')?.addEventListener(name, e => {
    const form = e.target.closest('form');
    if (form && guarded(form)) isDirty = true;
  });
  window.addEventListener('beforeunload', e => {
    if (isDirty) { e.preventDefault(); e.returnValue = ''; }
  });
  document.addEventListener('click', e => {
    const btn = e.target.closest('button,input');
    if (btn && btn.type === 'submit' && btn.form) btn.form._lastSubmitter = btn;
    const link = e.target.closest('a[href]');
    if (!link || link.hash === link.getAttribute('href') || link.getAttribute('href').startsWith('javascript:') ||
        link.target === '_blank' || link.hasAttribute('download') || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (!isOnline) { e.preventDefault(); blocked(); }
  });
  document.addEventListener('submit', async e => {
    const form = e.target;
    if (!isOnline) { e.preventDefault(); blocked(); return; }
    if (form.method.toLowerCase() === 'get' || form.hasAttribute('data-no-preprobe')) {
      if (guarded(form) || form.matches('.profile-actions') ||
          form.action === document.querySelector('.mobile-logout-form')?.action) isDirty = false;
      return;
    }
    const submitter = e.submitter || form._lastSubmitter;
    if (form.dataset.manacoProbePassed === '1') {
      delete form.dataset.manacoProbePassed;
      isDirty = false;
      showPendingSubmission(form, submitter);
      return;
    }
    e.preventDefault();
    if (form.dataset.probing === '1') return;
    form.dataset.probing = '1';
    if (submitter) submitter.disabled = true;
    const ok = await probeHealth();
    if (submitter) submitter.disabled = false;
    delete form.dataset.probing;
    if (ok) {
      form.dataset.manacoProbePassed = '1';
      submitter ? form.requestSubmit(submitter) : form.requestSubmit();
    } else alert?.focus();
  });
  window.addEventListener('offline', () => setConnectivityState(false));
  window.addEventListener('online', () => { void probeHealth(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !isOnline) void probeHealth(); });
  document.querySelector('#retry-connectivity-btn')?.addEventListener('click', async e => {
    e.currentTarget.disabled = true;
    const button = e.currentTarget;
    await probeHealth();
    button.disabled = false;
  });
  setConnectivityState(isOnline);
});
