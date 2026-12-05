(() => {
  const board = document.querySelector('[data-outreach-board]');
  const dialog = document.getElementById('outreach-dialog');
  if (!board || !dialog) return;
  const content = dialog.querySelector('[data-outreach-dialog-content]');
  const dateDialog = document.getElementById('outreach-date-dialog');
  const dateForm = dateDialog.querySelector('form');
  const feedback = document.querySelector('[data-board-feedback]');
  let dragged;
  let openedCard;
  let opener;
  let pending = false;
  let expanding = false;

  function message(text, error = false) {
    feedback.textContent = text;
    feedback.classList.toggle('warning', error);
  }

  function showDate() {
    const hidden = content.querySelector('[data-outreach-stage]').value !== 'later';
    content.querySelector('[data-board-date]').hidden = hidden;
    content.querySelector('[name=follow_up_on]').disabled = hidden;
  }

  function adjustCount(column, delta) {
    if (!column || !delta) return;
    const count = column.querySelector('.outreach-count');
    count.textContent = Number(count.textContent) + delta;
    column.querySelector('[data-empty]').hidden = Boolean(column.querySelector('[data-outreach-card]'));
  }

  function updateCard(card, data, column) {
    const details = card.querySelector('template').content;
    details.querySelector('[name=previous_status]').value = data.status;
    details.querySelector('[name=previous_reply]').value = data.reply_state;
    details.querySelector('[value=no_reply]').hidden = data.status !== 'В работе';
    const stage = details.querySelector('[data-outreach-stage]');
    for (const option of stage.options) option.defaultSelected = option.value === column;
    const date = data.follow_up_on || '';
    details.querySelector('[name=follow_up_on]').defaultValue = date;
    details.querySelector('[data-board-date]').hidden = column !== 'later';
    card.dataset.followUp = date;
    const reminder = card.querySelector('[data-card-return]');
    reminder.hidden = !date;
    reminder.classList.toggle('warning', !!date && date <= board.dataset.today);
    reminder.textContent = date ? 'Вернуться ' + date.split('-').reverse().join('.') : '';
    card.querySelector('[data-card-date]').textContent = data.last_outreach || 'Обращение не отмечено';
    const channel = card.querySelector('[data-card-channel]');
    channel.hidden = !data.last_outreach;
    channel.textContent = data.channel || 'Канал не указан';
    details.querySelector('[data-detail-last]').textContent =
      data.last_outreach ? 'Последнее обращение ' + data.last_outreach : '';
  }

  async function save(card, action, changes = {}) {
    if (pending || expanding) return;
    const source = card.closest('[data-column]');
    const column = changes.column || source.dataset.column;
    const dueOnly = board.dataset.dueOnly === '1';
    const willBeDue = action === 'board_move'
      ? column === 'later' && changes.follow_up_on && changes.follow_up_on <= board.dataset.today
      : action === 'record_channel' && !!card.dataset.followUp && card.dataset.followUp <= board.dataset.today;
    const wasDue = !!card.dataset.followUp && card.dataset.followUp <= board.dataset.today;
    const removal = ['refusal', 'client', 'no_reply'].includes(action) || (dueOnly && !willBeDue);
    const destination = removal ? null : board.querySelector('[data-column="' + column + '"]');
    const changed = source !== destination;
    const next = card.nextSibling;
    const form = card.querySelector('template').content.querySelector('form');
    const data = new FormData(form);
    data.set('action', action);
    for (const [key, value] of Object.entries(changes)) data.set(key, value);

    pending = true;
    board.setAttribute('aria-busy', 'true');
    if (changed) {
      if (destination) {
        destination.querySelector('[data-outreach-stack]').prepend(card);
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
          card.animate([{opacity: .65, transform: 'translateY(-5px)'}, {opacity: 1, transform: 'none'}], 160);
        }
      } else {
        card.remove();
      }
      adjustCount(source, -1);
      adjustCount(destination, 1);
    }
    message('');
    try {
      const response = await fetch(form.getAttribute('action'), {
        method: 'POST', body: data, headers: {'Accept': 'application/json', 'X-Outreach-Board': '1'},
      });
      if (response.redirected) throw new Error('Войдите в CRM повторно.');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Не удалось сохранить изменение.');
      if (destination) updateCard(card, result, column);
      const due = document.querySelector('[data-due-count]');
      const nowDue = !!result.follow_up_on && result.follow_up_on <= board.dataset.today;
      due.textContent = Number(due.textContent) + Number(nowDue) - Number(wasDue);
      message(action === 'refusal' ? 'Отказ сохранён.' : 'Сохранено.');
    } catch (error) {
      if (changed) {
        source.querySelector('[data-outreach-stack]').insertBefore(card, next);
        adjustCount(source, 1);
        adjustCount(destination, -1);
      }
      message(error.message || 'Не удалось сохранить изменение.', true);
    } finally {
      pending = false;
      board.removeAttribute('aria-busy');
    }
  }

  async function expand(button) {
    if (pending || expanding) return;
    expanding = true;
    button.disabled = true;
    const column = button.closest('[data-column]');
    const url = new URL(location.href);
    url.searchParams.set('column', column.dataset.column);
    url.searchParams.set('limit', button.dataset.outreachMore);
    try {
      const response = await fetch(url);
      if (!response.ok || response.redirected) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const replacement = page.querySelector('[data-column]');
      if (!replacement) throw new Error();
      column.replaceWith(replacement);
    } catch (_) {
      message('Не удалось загрузить остальные карточки.', true);
      button.disabled = false;
    } finally {
      expanding = false;
    }
  }

  board.addEventListener('click', event => {
    const more = event.target.closest('[data-outreach-more]');
    if (more) {
      expand(more);
      return;
    }
    if (pending || expanding) return;
    const card = event.target.closest('[data-outreach-card]');
    if (!card) return;
    if (event.target.closest('[data-quick-refusal]')) {
      save(card, 'refusal');
      return;
    }
    const trigger = event.target.closest('[data-outreach-open]');
    if (!trigger) return;
    openedCard = card;
    opener = trigger;
    content.replaceChildren(card.querySelector('template').content.cloneNode(true));
    showDate();
    dialog.showModal();
    if (trigger.hasAttribute('data-outreach-tasks')) {
      content.querySelector('[data-board-task-details]')?.scrollIntoView({block: 'nearest'});
    }
  });

  content.addEventListener('change', event => {
    if (event.target.matches('[data-outreach-stage]')) showDate();
  });
  content.addEventListener('submit', event => {
    event.preventDefault();
    const action = event.submitter?.value || 'board_move';
    const fields = new FormData(event.target);
    if (action === 'board_move' && fields.get('column') === 'later' && !fields.get('follow_up_on')) {
      content.querySelector('[name=follow_up_on]').focus();
      return;
    }
    if (action === 'record_channel' && !fields.get('channel')) {
      content.querySelector('[name=channel]').focus();
      return;
    }
    dialog.close();
    if (action === 'board_move') {
      save(openedCard, action, {column: fields.get('column'), follow_up_on: fields.get('follow_up_on')});
    } else {
      save(openedCard, action, action === 'record_channel' ? {channel: fields.get('channel')} : {});
    }
  });
  dialog.querySelector('[data-outreach-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => opener?.focus({preventScroll: true}));

  let deferredCard;
  dateForm.addEventListener('submit', event => {
    event.preventDefault();
    const card = deferredCard;
    const follow_up_on = new FormData(dateForm).get('follow_up_on');
    dateDialog.close();
    if (card) save(card, 'board_move', {column: 'later', follow_up_on});
  });
  dateDialog.addEventListener('close', () => { deferredCard = null; });
  dateForm.querySelector('[data-date-cancel]').addEventListener('click', () => dateDialog.close());

  function endDrag() {
    dragged?.classList.remove('is-dragging');
    dragged = null;
    board.querySelectorAll('.is-drop-target').forEach(column => column.classList.remove('is-drop-target'));
  }

  board.addEventListener('dragstart', event => {
    const card = event.target.closest('[data-outreach-card]');
    if (!card || pending || expanding || event.target.closest('a, input, select, [data-quick-refusal]')) {
      if (card) event.preventDefault();
      return;
    }
    dragged = card;
    card.classList.add('is-dragging');
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', card.querySelector('h3').textContent.trim());
  });
  board.addEventListener('dragend', endDrag);
  board.addEventListener('dragover', event => {
    const column = event.target.closest('[data-column]');
    if (!dragged || !column || column === dragged.closest('[data-column]')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    board.querySelectorAll('[data-column]').forEach(item => item.classList.toggle('is-drop-target', item === column));
  });
  board.addEventListener('dragleave', event => {
    const column = event.target.closest('[data-column]');
    if (column && !column.contains(event.relatedTarget)) column.classList.remove('is-drop-target');
  });
  board.addEventListener('drop', event => {
    const column = event.target.closest('[data-column]');
    if (!dragged || !column || column === dragged.closest('[data-column]')) return;
    event.preventDefault();
    const card = dragged;
    endDrag();
    if (column.dataset.column === 'later') {
      deferredCard = card;
      dateForm.reset();
      dateDialog.showModal();
    } else {
      save(card, 'board_move', {column: column.dataset.column});
    }
  });
})();
