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
    // Closes the form below a problem. On a page of its own the form has no panel, and the link leads back.
    const panel = event.target.closest('[data-nbi-close]')?.closest('[data-nbi-panel]');
    if (panel) {
      event.preventDefault();
      panel.replaceChildren();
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
    if (button.closest('tr')) return; // the row itself shows it, and a wider button would move the columns
    setTimeout(() => {
      const spinner = document.createElement('span');
      spinner.className = 'spinner-border spinner-border-sm me-2';
      spinner.setAttribute('aria-hidden', 'true');
      button.prepend(spinner);
      button.setAttribute('aria-busy', 'true');
    }, 300);
  });
  // Skip Row, Include Row, Save Row and Skip Rows update the page in place, so nothing moves and nothing flashes.
  // [data-nbi-refresh] loads the content of the page again through htmx, which also prepares the new buttons and fields.
  const refresh = document.querySelector('[data-nbi-refresh]');
  if (refresh) {
    const content = () => document.getElementById('nbi-check');
    const rows = () => [...content().querySelectorAll('tr[data-nbi-row]')];
    const scrolled = () => [...content().querySelectorAll('.nbi-steps, .table-responsive')];
    let waiting = 0;
    let last = Promise.resolve();
    let current = '';
    let before = null;

    document.addEventListener('submit', event => {
      const form = event.target;
      if (!form.matches('[data-nbi-stay]') || !event.submitter || event.submitter.matches('[data-nbi-leave]')) return;
      event.preventDefault();
      const url = form.getAttribute('action'); // form.action is the button of that name
      const body = new FormData(form, event.submitter);
      current = form.dataset.nbiStay;
      // The answer shows at once. The server confirms it a moment later.
      const row = form.closest('tr');
      if (row) row.classList.toggle('nbi-skipped', event.submitter.value === 'skip');
      form.closest('.modal')?.querySelector('[data-bs-dismiss]')?.click();
      waiting += 1;
      // One after another, because every answer changes the same import. The page is updated after the last one.
      last = last.then(async () => {
        const response = await fetch(url, { method: 'POST', body, redirect: 'manual' });
        if (response.type !== 'opaqueredirect') throw new Error(response.status);
        waiting -= 1;
        if (!waiting) refresh.dispatchEvent(new Event('nbi-refresh'));
      }).catch(() => window.location.reload()); // shows what was saved, or the page to sign in
    });

    for (const name of ['htmx:responseError', 'htmx:sendError']) {
      refresh.addEventListener(name, () => window.location.reload());
    }
    document.addEventListener('htmx:beforeSwap', event => {
      if (event.detail.requestConfig?.elt !== refresh) return;
      if (waiting) {
        event.detail.shouldSwap = false; // another row was clicked in the meantime, so a newer page follows
      } else if (!event.detail.serverResponse.includes('id="nbi-check"')) {
        event.detail.shouldSwap = false; // another page, such as the progress of a check by another user
        window.location.reload();
      } else {
        before = {
          tops: new Map(rows().map(row => [row.dataset.nbiRow, row.getBoundingClientRect().top])),
          lefts: scrolled().map(part => part.scrollLeft),
          card: document.getElementById('nbi-rows').getBoundingClientRect().top,
        };
      }
    });

    // Moves the new list to where the old one was. A row that has left the list gives its place to the next one.
    const place = () => {
      scrolled().forEach((part, index) => { part.scrollLeft = before.lefts[index] ?? 0; });
      const top = before.tops.get(current);
      if (current && (top === undefined || top < 0 || top > window.innerHeight)) return null; // the user is elsewhere
      const numbers = [...before.tops.keys()];
      const found = new Map(rows().map(row => [row.dataset.nbiRow, row]));
      const next = numbers.slice(numbers.indexOf(current)).find(number => found.has(number));
      const row = current ? found.get(next) : null;
      const [part, target] = row ? [row, top] : [document.getElementById('nbi-rows'), before.card];
      window.scrollBy({ top: part.getBoundingClientRect().top - target, behavior: 'instant' });
      return row;
    };
    document.addEventListener('htmx:afterSwap', event => {
      if (event.detail.requestConfig?.elt === refresh) place();
    });
    document.addEventListener('htmx:afterSettle', event => {
      if (event.detail.requestConfig?.elt !== refresh) return;
      // NetBox has now replaced the select fields above the list, which can change their height.
      const row = place();
      if (document.activeElement === document.body) {
        row?.querySelector('[data-nbi-stay] button')?.focus({ preventScroll: true });
      }
    });
  }

  // Back from the next page: show the page as it was before the click.
  window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload(); });
})();
