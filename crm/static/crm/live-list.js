(() => {
  const form = document.getElementById('company-filters');
  const input = document.getElementById('company-search');
  const note = document.getElementById('list-update-note');
  if (!form || !input || !note) return;

  let debounce;
  let active;
  const scrollKey = 'crm-company-list-scroll';
  const pageKey = () => location.pathname + '?' + new URLSearchParams(location.search).toString();

  function editing() {
    const table = document.getElementById('company-table');
    return document.querySelector('input[name="selected"]:checked, dialog[open], [data-inline-status][data-saving], [data-lead-form][aria-busy="true"], [data-copy-company][aria-busy="true"]') || table?.contains(document.activeElement);
  }

  function syncSearch(params) {
    const q = params.get('q') || '';
    const query = params.toString();
    const filterInput = document.querySelector('#filters-dialog input[name="q"]');
    if (filterInput) filterInput.value = q;
    const selectionInput = document.querySelector('#save-selection-dialog input[name="filters"]');
    params.delete('page');
    if (selectionInput) selectionInput.value = params.toString();
    document.querySelectorAll('[data-export-form] button[formaction]').forEach(button => {
      const url = new URL(button.formAction);
      const format = url.searchParams.get('format');
      url.search = query;
      if (format) url.searchParams.set('format', format);
      button.formAction = url.toString();
    });
    document.querySelectorAll('.page-tabs .page-tab').forEach(link => {
      const url = new URL(link.href);
      if (q) url.searchParams.set('q', q);
      else url.searchParams.delete('q');
      link.href = url.toString();
    });
    const lookup = document.querySelector('.page-actions a[href*="#lookup"]');
    if (lookup) {
      const url = new URL(lookup.href);
      url.searchParams.set('unp', q);
      lookup.href = url.toString();
    }
  }

  async function load(params, search = false) {
    active?.abort();
    const controller = new AbortController();
    active = controller;
    const query = params.toString();
    if (search) note.textContent = 'Ищу в базе CRM…';
    try {
      const response = await fetch('/companies/fragment/?' + query, {
        cache: 'no-store', signal: controller.signal,
      });
      if (!response.ok || response.redirected) throw new Error();
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const table = doc.getElementById('company-table');
      if (controller.signal.aborted || (!search && editing())) return;
      if (!table) throw new Error();
      const previous = document.getElementById('company-table');
      const scroll = previous.querySelector('.table-scroll')?.scrollLeft || 0;
      previous.replaceWith(table);
      const container = table.querySelector('.table-scroll');
      if (container) container.scrollLeft = scroll;
      if (search) {
        history.replaceState(history.state, '', query ? '/?' + query : '/');
        document.querySelector('.active-filters')?.replaceWith(doc.querySelector('.active-filters'));
        syncSearch(params);
      }
      document.dispatchEvent(new Event('crm:table-updated'));
      note.textContent = search ? 'Результаты поиска обновлены.' : 'Таблица обновлена без сброса фильтров.';
    } catch (error) {
      if (error.name !== 'AbortError') note.textContent = 'Не удалось обновить таблицу. Попробуйте ещё раз.';
    } finally {
      if (active === controller) active = null;
    }
  }

  function search() {
    clearTimeout(debounce);
    debounce = null;
    const params = new URLSearchParams(new FormData(form));
    // Keep an omitted default sort omitted. It has the same server ordering.
    if (params.get('sort') === 'added') params.delete('sort');
    for (const [key, value] of [...params]) {
      if (!value) params.delete(key);
    }
    load(params, true);
  }

  input.addEventListener('input', event => {
    clearTimeout(debounce);
    active?.abort();
    if (!event.isComposing) debounce = setTimeout(search, 350);
  });
  input.addEventListener('compositionend', () => {
    clearTimeout(debounce);
    debounce = setTimeout(search, 350);
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    search();
  });
  document.addEventListener('click', event => {
    if (!event.target.closest('[data-company-navigation]')) return;
    try {
      const horizontal = document.querySelector('#company-table .table-scroll')?.scrollLeft || 0;
      sessionStorage.setItem(scrollKey, JSON.stringify({page: pageKey(), vertical: window.scrollY, horizontal}));
    } catch (_) {
      // The return URL still works when browser storage is disabled.
    }
  });
  window.addEventListener('pageshow', () => {
    try {
      const position = JSON.parse(sessionStorage.getItem(scrollKey));
      if (position?.page !== pageKey()) return;
      sessionStorage.removeItem(scrollKey);
      requestAnimationFrame(() => {
        window.scrollTo({top: position.vertical, behavior: 'instant'});
        const container = document.querySelector('#company-table .table-scroll');
        if (container) container.scrollLeft = position.horizontal;
      });
    } catch (_) {}
  });
  setInterval(() => {
    if (!document.hidden && !debounce && !active && !editing()) {
      load(new URLSearchParams(location.search));
    }
  }, 15000);
})();
