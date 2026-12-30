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
  // The settings behind the gear of a column. A line below the sample values says what is selected.
  const updateCleanUp = (row, matched) => {
    const part = name => row.querySelector(`[data-nbi-${name}]`);
    const field = row.querySelector('select[name^="column-"]').value;
    const has = list => columns.dataset[list].split(' ').includes(field);
    const domain = part('domain');
    const fullName = part('full-name');
    part('clean').classList.toggle('invisible', !has('nbiCase'));
    if (domain) domain.hidden = !has('nbiDomains');
    if (fullName) {
      fullName.hidden = field !== 'name' || matched.has('mgmt_dns');
      fullName.querySelector('input').disabled = !domain.querySelector('input').checked;
    }
    const selected = [part('clean').querySelector('select').selectedOptions[0]?.dataset.nbiShort];
    for (const label of part('clean').querySelectorAll('label.form-check')) {
      const input = label.querySelector('input');
      if (input.checked && !input.disabled && !label.closest('[hidden]')) selected.push(input.dataset.nbiShort);
    }
    const text = selected.filter(Boolean).join(', ');
    part('clean-text').textContent = text.charAt(0).toUpperCase() + text.slice(1);
    part('clean-text').hidden = !text || !has('nbiCase');
  };
  const update = () => {
    const matched = new Set([...columns.querySelectorAll('select[name^="column-"]')].map(select => select.value));
    for (const part of document.querySelectorAll('[data-nbi-needs]')) {
      part.hidden = !('nbiAlways' in part.dataset) && !part.dataset.nbiNeeds.split(' ').some(name => matched.has(name));
    }
    for (const part of document.querySelectorAll('[data-nbi-lacks]')) {
      part.hidden = matched.has(part.dataset.nbiLacks);
    }
    for (const row of columns.querySelectorAll('tbody tr')) updateCleanUp(row, matched);
  };
  if (columns) {
    columns.addEventListener('change', event => {
      if (!event.target.name.startsWith('column-')) return update();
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

  // Step 2: the lines under "Add Values to Every Row". A new line is ready for its field, and then for its value.
  const values = document.getElementById('nbi-constants');
  if (values) {
    new MutationObserver(() => {
      values.closest('[data-nbi-constants]').hidden = !values.querySelector('tr');
    }).observe(values, { childList: true });
    // The message about a missing value goes away with the value.
    values.addEventListener('change', event => {
      event.target.closest('td').querySelector('[data-nbi-error]')?.remove();
    });
    document.addEventListener('htmx:afterSettle', event => {
      const line = event.target;
      if (!line.matches?.('[data-nbi-constant]')) return;
      update();
      const input = line.querySelector(line.dataset.nbiConstant ? 'td:nth-child(2) :is(select, textarea, input)' : 'select');
      (input.tomselect || input).focus();
    });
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

  // "Add new" in a list of objects opens a field for the name.
  document.addEventListener('change', event => {
    const name = document.getElementById(event.target.dataset?.nbiNew);
    if (!name) return;
    name.hidden = event.target.value !== '+new';
    if (!name.hidden) name.focus();
  });

  // The arrow of a row opens all its columns below it.
  const unfold = (button, isOpen) => {
    button.setAttribute('aria-expanded', isOpen);
    button.closest('table').querySelector(`#${button.dataset.nbiDetails}`).hidden = !isOpen;
  };
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-nbi-details]');
    if (button) unfold(button, button.getAttribute('aria-expanded') !== 'true');
  });

  // One click is enough, also when the server needs a while. Then the button shows that work is under way.
  document.addEventListener('submit', event => {
    const button = event.submitter;
    if (!button || !event.target.matches('[data-nbi-once]')) return;
    if (button.closest('tr')) return; // the row itself shows it, and the button must not flicker
    setTimeout(() => { button.disabled = true; });
    setTimeout(() => {
      if (!button.disabled) return; // the page was updated in the meantime
      const spinner = document.createElement('span');
      spinner.className = 'spinner-border spinner-border-sm me-2';
      spinner.setAttribute('aria-hidden', 'true');
      button.prepend(spinner);
      button.setAttribute('aria-busy', 'true');
    }, 300);
  });
  // Check Rows: the selected rows, for Edit Selected Rows. The check boxes keep their state when the list is updated.
  let everything = 0; // the number of rows when all rows of the filter are selected, also those on other pages
  let lastBox = null;
  // The hidden new version of the list has the same ids, so this looks only inside the visible one.
  const selectable = () => [...document.getElementById('nbi-rows').querySelectorAll('[data-nbi-select]')];
  const showSelection = () => {
    const form = document.getElementById('nbi-select');
    if (!form) return;
    const all = form.elements.all;
    const total = Number(all.dataset.nbiCount);
    const boxes = selectable();
    const selected = boxes.filter(box => box.checked).length;
    // After a change, the filter can find other rows than those that were selected.
    if (everything !== total || selected < boxes.length) everything = 0;
    all.value = everything || '';
    const count = everything || selected;
    const text = form.querySelector('[data-nbi-selected]');
    const { nbiNone, nbiOne, nbiMany } = text.dataset;
    text.textContent = !count ? nbiNone : count === 1 ? nbiOne : nbiMany.replace('{count}', count);
    form.querySelector('[type=submit]').disabled = !count;
    const isPage = boxes.length > 0 && selected === boxes.length;
    form.querySelector('[data-nbi-select-all]').hidden = !isPage || everything > 0 || total <= boxes.length;
    const page = document.getElementById('nbi-rows').querySelector('[data-nbi-select-page]');
    page.checked = isPage;
    page.indeterminate = selected > 0 && !isPage;
  };
  document.addEventListener('click', event => {
    if (event.target.matches('[data-nbi-select-page]')) {
      for (const box of selectable()) box.checked = event.target.checked;
    } else if (event.target.matches('[data-nbi-select]')) {
      // Shift selects all rows from the previous one to this one, as in NetBox's own lists.
      const boxes = selectable();
      const [from, to] = [boxes.indexOf(lastBox), boxes.indexOf(event.target)].sort((a, b) => a - b);
      if (event.shiftKey && from >= 0) for (const box of boxes.slice(from, to)) box.checked = event.target.checked;
      lastBox = event.target;
    } else if (event.target.closest('[data-nbi-select-all]')) {
      everything = Number(document.getElementById('nbi-select').elements.all.dataset.nbiCount);
    } else {
      return;
    }
    showSelection();
  });
  showSelection();

  // Corrections, edited rows and new checks update the page in place: only what is different changes.
  // [data-nbi-refresh] loads the new content into the hidden #nbi-next. There htmx and NetBox prepare its buttons and
  // fields, before anything of it is visible.
  const refresh = document.querySelector('[data-nbi-refresh]');
  if (refresh) {
    const content = document.getElementById('nbi-check');
    const next = document.getElementById('nbi-next');
    let waiting = 0;
    let last = Promise.resolve();
    let current = '';
    let keepColumns = true;

    document.addEventListener('submit', event => {
      const form = event.target;
      const button = event.submitter;
      if (!form.matches('[data-nbi-stay]') || !button || button.matches('[data-nbi-leave]')) return;
      event.preventDefault();
      const url = form.getAttribute('action'); // form.action is the button of that name
      const body = new FormData(form, button);
      current = form.dataset.nbiStay;
      keepColumns = button.value !== 'save'; // an edited value can need a column of its own
      // The answer shows at once. The server confirms it a moment later.
      const row = form.closest('tr[data-nbi-row]');
      if (row) {
        const skips = button.value === 'skip';
        row.classList.toggle('nbi-skipped', skips);
        button.value = skips ? 'use' : 'skip';
      }
      form.closest('.modal')?.querySelector('[data-bs-dismiss]')?.click();
      waiting += 1;
      clearTimeout(timer);
      // One after another, because every answer changes the same import. The page is updated after the last one.
      last = last.then(async () => {
        const response = await fetch(url, { method: 'POST', body, redirect: 'manual' });
        if (response.ok) return send(form, button); // a page that says what is wrong with the form
        if (response.type !== 'opaqueredirect') throw new Error(response.status);
        form.closest('[data-nbi-panel]')?.replaceChildren();
        waiting -= 1;
        if (!waiting) refresh.dispatchEvent(new Event('nbi-refresh'));
      }).catch(() => window.location.reload()); // shows what was saved, or the page to sign in
    });

    // Sends a form the usual way, with the button that was clicked. Nothing was saved the first time.
    const send = (form, button) => {
      const action = document.createElement('input');
      Object.assign(action, { type: 'hidden', name: button.name, value: button.value });
      form.append(action);
      HTMLFormElement.prototype.submit.call(form);
    };

    // The rows are checked again when something has changed: here, or in NetBox while the user was away. The server
    // knows if a check is needed. A large file is checked in the background, and the page asks for the progress.
    const PAUSE = 1500; // after a change, because the next one often follows at once
    let timer = 0;
    let isAsking = false;
    const showChecking = text => {
      const status = document.getElementById('nbi-status');
      status.querySelector('[data-nbi-checking]').hidden = false;
      status.querySelector('[data-nbi-checked]').hidden = true;
      const progress = status.querySelector('[data-nbi-progress]');
      if (text && progress.textContent !== text) progress.textContent = text;
    };
    const ask = async method => {
      clearTimeout(timer);
      if (isAsking || waiting) return;
      isAsking = true;
      // A small file is checked before the answer comes.
      const slow = setTimeout(showChecking, 400);
      let answer = null;
      try {
        const token = refresh.querySelector('[name=csrfmiddlewaretoken]').value;
        const response = await fetch(refresh.dataset.nbiRefresh, { method, headers: { 'X-CSRFToken': token } });
        answer = await response.json();
      } catch { /* no connection for a moment, or signed out */ }
      clearTimeout(slow);
      isAsking = false;
      if (waiting) return; // the answer is about the rows before the last change
      if (!answer) {
        timer = setTimeout(ask, 10000, 'POST');
      } else if (answer.is_checking) {
        showChecking(answer.text);
        timer = setTimeout(ask, 2000, 'GET');
      } else if (answer.is_done || !document.querySelector('#nbi-status [data-nbi-checking]').hidden) {
        current = 'check';
        keepColumns = true;
        refresh.dispatchEvent(new Event('nbi-refresh'));
      }
    };
    const checkLater = () => {
      clearTimeout(timer);
      if ('nbiWaiting' in content.dataset) timer = setTimeout(ask, PAUSE, 'POST');
    };
    if ('nbiWaiting' in content.dataset) checkLater(); else ask('POST');
    // Back from another tab or window, where something may have been added to NetBox.
    window.addEventListener('focus', () => {
      if (!('nbiWaiting' in content.dataset)) ask('POST');
    });

    // The list keeps its rows and columns, so that nothing moves up into the place of a skipped row.
    refresh.addEventListener('htmx:configRequest', event => {
      const list = (selector, name) => [...content.querySelectorAll(selector)].map(part => part.dataset[name]).join(',');
      event.detail.parameters.rows = list('tr[data-nbi-row]', 'nbiRow');
      if (keepColumns) event.detail.parameters.columns = list('th[data-nbi-column]', 'nbiColumn');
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
      }
    });
    document.addEventListener('htmx:afterSettle', event => {
      const fresh = next.firstElementChild;
      if (event.detail.requestConfig?.elt !== refresh || !fresh) return;
      // Rows that are open stay open.
      for (const button of content.querySelectorAll('[data-nbi-details][aria-expanded="true"]')) {
        const same = fresh.querySelector(`[data-nbi-details="${button.dataset.nbiDetails}"]`);
        if (same) unfold(same, true);
      }
      if (!waiting) inPlace(() => change(content, fresh));
      for (const select of next.querySelectorAll('select')) select.tomselect?.destroy();
      next.replaceChildren();
      if (!waiting) checkLater();
    });

    // Runs `update` and keeps in its place on the screen what the user is looking at.
    const inPlace = update => {
      const card = document.getElementById('nbi-rows');
      const top = part => part.getBoundingClientRect().top;
      const isVisible = part => top(part) >= 0 && top(part) <= window.innerHeight;
      let parts = [card];
      if (current === 'problems' || current === 'check') {
        // What is below the mouse, or else the first part on the screen that is still there afterwards.
        const all = '[data-nbi-key], tr[data-nbi-row]';
        parts = [...content.querySelectorAll(`:is(${all}):hover`)].reverse().concat(...content.querySelectorAll(all));
      } else if (current === 'rows') {
        // After Edit Rows, the first row: the line about the filter above the list can disappear.
        parts = [...card.querySelectorAll('tr[data-nbi-row]')];
      } else if (current) {
        parts = [...card.querySelectorAll(`tr[data-nbi-row="${current}"]`)];
      }
      const places = parts.filter(isVisible).map(part => [part, top(part)]);
      update();
      showSelection();
      card.style.marginTop = '';
      content.style.paddingBottom = '';
      const [part, before] = places.find(([item]) => item.isConnected) || [];
      if (!part) return; // the user is looking at something else
      const moved = () => top(part) - before;
      window.scrollBy({ top: moved(), behavior: 'instant' });
      // At the start or the end of the page, scrolling is not enough. Then a gap takes the place of what is gone.
      if (moved() < -0.5 && card.contains(part)) card.style.marginTop = `${-moved()}px`;
      if (moved() > 0.5) {
        content.style.paddingBottom = `${moved()}px`;
        window.scrollBy({ top: moved(), behavior: 'instant' });
      }
    };

    // Makes `old` equal to `fresh`, and leaves alone what is equal already: also what was typed, selected or opened.
    const change = (old, fresh) => {
      if (old.isEqualNode(fresh)) return;
      for (const { name } of [...old.attributes]) {
        if (!fresh.hasAttribute(name) && name !== 'open') old.removeAttribute(name);
      }
      for (const { name, value } of [...fresh.attributes]) {
        if (old.getAttribute(name) !== value) old.setAttribute(name, value);
      }
      if (old.matches('[data-nbi-panel]')) return; // the open form of a problem is not part of the page
      let place = old.firstChild;
      for (const node of [...fresh.childNodes]) {
        if (isWidget(node)) continue; // moves together with its select field
        const match = counterpart(place, node);
        if (match) {
          if (match !== place) old.insertBefore(match, place);
          if (match.nodeType !== Node.ELEMENT_NODE) {
            if (match.data !== node.data) match.data = node.data;
          } else if (match.tagName !== 'SELECT') {
            change(match, node);
          }
          place = match.nextSibling;
          if (isWidget(place)) place = place.nextSibling;
        } else {
          const widget = isWidget(node.nextSibling) ? node.nextSibling : null;
          old.insertBefore(node, place);
          if (widget) old.insertBefore(widget, place);
        }
      }
      while (place) {
        const gone = place;
        place = isWidget(place.nextSibling) ? place.nextSibling.nextSibling : place.nextSibling;
        gone.tomselect?.destroy(); // removes the list after it, too
        gone.remove();
      }
    };

    // The list that NetBox draws for a select field, right after the field itself.
    const isWidget = node => Boolean(node?.classList?.contains('ts-wrapper'));
    const keyOf = node => node.dataset?.nbiRow || node.dataset?.nbiKey || node.id || '';
    const options = select => [...select.options].map(option => `${option.value}\n${option.text}`).sort().join('\n');

    // The node from `place` onward that `node` is the new version of.
    const counterpart = (place, node) => {
      for (let old = place; old; old = old.nextSibling) {
        if (old.nodeName !== node.nodeName || keyOf(old) !== keyOf(node) || isWidget(old)) continue;
        if (old.nodeName === 'SELECT' && options(old) !== options(node)) return null;
        // htmx has read this address already, so a changed one needs the new element.
        if (old.nodeType === Node.ELEMENT_NODE && old.getAttribute('hx-get') !== node.getAttribute('hx-get')) return null;
        return old;
      }
      return null;
    };
  }

  // Back from the next page: show the page as it was before the click.
  window.addEventListener('pageshow', event => { if (event.persisted) window.location.reload(); });
})();
