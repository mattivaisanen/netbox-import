// Small helpers for the pages of an import. Everything also works through htmx after a part of the page is replaced.
(() => {
  // Step 1: one object type for every way to add a file. Without it, what was added waits until a type is selected.
  const type = document.querySelector('[data-nbi-type]');
  let waiting = null;
  const hasType = retry => {
    if (type.value) return true;
    waiting = retry;
    document.querySelector('[data-nbi-type-missing]').hidden = false;
    type.closest('.card').scrollIntoView({block: 'center'});
    (type.tomselect || type).focus();
    return false;
  };
  if (type) {
    const forms = document.querySelectorAll('[data-nbi-needs-type]');
    const copy = () => { for (const form of forms) form.elements.type.value = type.value; };
    type.addEventListener('change', () => {
      copy();
      if (!type.value) return;
      document.querySelector('[data-nbi-type-missing]').hidden = true;
      const retry = waiting;
      waiting = null;
      if (retry) retry();
    });
    for (const form of forms) {
      form.addEventListener('submit', event => {
        if (hasType(() => form.requestSubmit(event.submitter))) return;
        event.preventDefault();
        event.stopPropagation();
      });
    }
    copy();
  }

  // A dropped or selected file is read at once.
  const drop = document.querySelector('.nbi-drop');
  if (drop) {
    const input = drop.querySelector('input[type=file]');
    const form = input.form;
    const send = () => {
      if (!input.files.length) return;
      drop.querySelector('[data-nbi-file-name]').textContent = input.files[0].name;
      if (!hasType(send)) return;
      drop.querySelector('[data-nbi-idle]').hidden = true;
      drop.querySelector('[data-nbi-reading]').hidden = false;
      form.submit();
    };
    input.addEventListener('change', send);
    for (const name of ['dragenter', 'dragover']) {
      drop.addEventListener(name, event => { event.preventDefault(); drop.classList.add('is-over'); });
    }
    for (const name of ['dragleave', 'drop']) {
      drop.addEventListener(name, () => drop.classList.remove('is-over'));
    }
    drop.addEventListener('drop', event => {
      event.preventDefault();
      if (event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        send();
      }
    });
  }

  // Step 2: options that depend on a field are shown only when a column is matched to it.
  const columns = document.querySelector('[data-nbi-columns]');
  const update = () => {
    const matched = new Set([...columns.querySelectorAll('select')].map(select => select.value));
    for (const part of document.querySelectorAll('[data-nbi-needs]')) {
      part.hidden = !('nbiAlways' in part.dataset) && !part.dataset.nbiNeeds.split(' ').some(name => matched.has(name));
    }
    for (const part of document.querySelectorAll('[data-nbi-lacks]')) {
      part.hidden = matched.has(part.dataset.nbiLacks);
    }
  };
  if (columns) {
    columns.addEventListener('change', event => {
      const row = event.target.closest('tr');
      const value = event.target.value;
      const state = value === 'comments' ? 'comments' : value ? 'matched' : 'ignored';
      for (const badge of row.querySelectorAll('[data-nbi-state]')) {
        badge.hidden = badge.dataset.nbiState !== state;
      }
      update();
    });
    update();
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-nbi-remove]');
    if (button) button.closest(button.dataset.nbiRemove).remove();
    // Closes the form below a problem.
    const close = event.target.closest('[data-nbi-close]');
    if (close) {
      event.preventDefault();
      close.closest('[data-nbi-panel]').replaceChildren();
    }
    // Shows a part of the page and hides the button's own part.
    const show = event.target.closest('[data-nbi-show]');
    if (show) {
      document.getElementById(show.dataset.nbiShow).hidden = false;
      show.closest('[data-nbi-hides]')?.setAttribute('hidden', '');
    }
  });

  // One click is enough, also when the server needs a while. Then the button shows that work is under way.
  document.addEventListener('submit', event => {
    const button = event.submitter;
    if (!button || !event.target.matches('[data-nbi-once]')) return;
    setTimeout(() => { button.disabled = true; });
    setTimeout(() => {
      const spinner = document.createElement('span');
      spinner.className = 'spinner-border spinner-border-sm me-2';
      spinner.setAttribute('aria-hidden', 'true');
      button.prepend(spinner);
      button.setAttribute('aria-busy', 'true');
    }, 300);
  });
  // Back from the next page: show the page as it was before the click.
  window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload(); });
})();
